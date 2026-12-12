"""calculate_attendance_summary, submit_leave_request."""
from datetime import date, timedelta
from typing import Literal, Optional

from pydantic import Field, model_validator

from .. import config
from ..core import (DeptId, EmpId, ErrorCode, IsoDate, StrictModel, ToolError, ToolOutput,
                    get_department_or_raise, get_employee_or_raise, require_self_or_roles, tool)

ALL_ROLES = ("employee", "manager", "approver")
AGENT = "Attendance & Leave Agent"


def weekdays_between(start: date, end: date) -> int:
    """Mon-Fri count, inclusive (the dataset has attendance on weekdays only)."""
    return sum(1 for i in range((end - start).days + 1)
               if (start + timedelta(days=i)).weekday() < 5)


def _ratio(n, d):
    return round(n / d, 4) if d else None


def attendance_summaries(db, start: date, end: date, employee_id=None, department_id=None) -> list:
    where, params = [], [start.isoformat(), end.isoformat()]
    if employee_id:
        where.append("e.employee_id = ?"); params.append(employee_id)
    else:
        where.append("e.active = 1")
    if department_id:
        where.append("e.department_id = ?"); params.append(department_id)
    rows = db.query(
        "SELECT e.employee_id, e.department_id, a.status, COUNT(a.status) AS c, "
        "COALESCE(SUM(a.hours_worked), 0) AS h FROM employees e "
        "LEFT JOIN attendance a ON a.employee_id = e.employee_id "
        "AND a.attendance_date BETWEEN ? AND ? "
        f"WHERE {' AND '.join(where)} GROUP BY e.employee_id, a.status ORDER BY e.employee_id",
        params)
    wd = weekdays_between(start, end)
    out: dict = {}
    for r in rows:
        s = out.setdefault(r["employee_id"], {
            "employee_id": r["employee_id"], "department_id": r["department_id"],
            "working_days": wd, "present": 0, "late": 0, "absent": 0, "leave": 0,
            "hours_worked": 0.0})
        if r["status"] in ("present", "late", "absent", "leave"):
            s[r["status"]] = r["c"]
        s["hours_worked"] += r["h"]
    for s in out.values():
        recorded = s["present"] + s["late"] + s["absent"] + s["leave"]
        worked_days = s["present"] + s["late"]
        s["records"] = recorded
        s["missing_records"] = max(wd - recorded, 0)
        s["expected_hours"] = (wd - s["leave"]) * config.STANDARD_DAILY_HOURS
        s["attendance_rate"] = _ratio(worked_days, worked_days + s["absent"])
        s["punctuality_rate"] = _ratio(s["present"], worked_days)
        s["hours_worked"] = round(s["hours_worked"], 2)
    return list(out.values())


# ------------------------------------------------------------------ calculate_attendance_summary
class AttendanceSummaryInput(StrictModel):
    start_date: IsoDate
    end_date: IsoDate
    employee_id: Optional[EmpId] = None
    department_id: Optional[DeptId] = None

    @model_validator(mode="after")
    def _range(self):
        if self.end_date < self.start_date:
            raise ValueError("end_date must be on or after start_date")
        if (self.end_date - self.start_date).days > 366:
            raise ValueError("date range cannot exceed 366 days")
        return self


@tool("calculate_attendance_summary", AttendanceSummaryInput, ALL_ROLES, agent=AGENT)
def calculate_attendance_summary(db, caller, a: AttendanceSummaryInput) -> ToolOutput:
    emp_id = a.employee_id
    if caller.role == "employee":
        if a.department_id or (emp_id and emp_id != caller.user_id):
            raise ToolError(ErrorCode.PERMISSION_DENIED, "You may only view your own attendance.")
        emp_id = caller.user_id
    if emp_id:
        require_self_or_roles(caller, emp_id, ("manager", "approver"), "attendance")
        get_employee_or_raise(db, emp_id)
    if a.department_id:
        get_department_or_raise(db, a.department_id)
    rows = attendance_summaries(db, a.start_date, a.end_date, emp_id, a.department_id)
    period = {"start_date": a.start_date.isoformat(), "end_date": a.end_date.isoformat()}
    if emp_id:
        s = rows[0]
        warnings = []
        if s["records"] == 0:
            warnings.append("No attendance records in this period; figures are not meaningful.")
        elif s["missing_records"]:
            warnings.append(f"{s['missing_records']} working day(s) have no attendance record.")
        return ToolOutput(data={"scope": "employee", "period": period, "summary": s},
                          message="Attendance summary calculated.", warnings=warnings,
                          evidence=[f"attendance:{emp_id}"])
    tot = {k: sum(r[k] for r in rows) for k in ("present", "late", "absent", "leave", "hours_worked")}
    tot["attendance_rate"] = _ratio(tot["present"] + tot["late"],
                                    tot["present"] + tot["late"] + tot["absent"])
    tot["hours_worked"] = round(tot["hours_worked"], 2)
    return ToolOutput(data={"scope": "department" if a.department_id else "company",
                            "period": period, "employee_count": len(rows),
                            "totals": tot, "employees": rows},
                      message="Attendance summary calculated.",
                      warnings=[] if rows else ["No active employees matched."],
                      evidence=["attendance"])


# ------------------------------------------------------------------ submit_leave_request
class SubmitLeaveInput(StrictModel):
    employee_id: EmpId
    leave_type: Literal["annual", "sick", "unpaid"]
    start_date: IsoDate
    end_date: IsoDate
    reason: Optional[str] = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _range(self):
        if self.end_date < self.start_date:
            raise ValueError("end_date must be on or after start_date")
        if (self.end_date - self.start_date).days + 1 > config.MAX_LEAVE_SPAN_DAYS:
            raise ValueError(f"leave cannot exceed {config.MAX_LEAVE_SPAN_DAYS} days")
        return self


def leave_available(db, employee_id: str, leave_type: str) -> float:
    """Balance minus days already requested (pending). Helper - Alaa's check_leave_balance
    can replace this at integration."""
    bal = db.one("SELECT * FROM leave_balances WHERE employee_id = ?", (employee_id,))
    if not bal:
        raise ToolError(ErrorCode.NOT_FOUND, f"No leave balance row for {employee_id}.")
    pending = db.one("SELECT COALESCE(SUM(days), 0) AS d FROM leave_requests WHERE employee_id = ? "
                     "AND leave_type = ? AND status = 'pending'", (employee_id, leave_type))["d"]
    return bal[f"{leave_type}_leave_balance"] - pending


def _pick_approver(db, emp: dict) -> Optional[str]:
    for sql, p in (
        ("SELECT employee_id FROM employees WHERE role='manager' AND active=1 AND department_id=? "
         "AND employee_id<>? ORDER BY employee_id", (emp["department_id"], emp["employee_id"])),
        ("SELECT employee_id FROM employees WHERE role='manager' AND active=1 "
         "AND department_id='DPT-05' AND employee_id<>? ORDER BY employee_id", (emp["employee_id"],)),
        ("SELECT employee_id FROM employees WHERE role='manager' AND active=1 "
         "AND employee_id<>? ORDER BY employee_id", (emp["employee_id"],)),
    ):
        r = db.one(sql, p)
        if r:
            return r["employee_id"]
    return None


@tool("submit_leave_request", SubmitLeaveInput, ALL_ROLES, agent=AGENT, write=True)
def submit_leave_request(db, caller, a: SubmitLeaveInput) -> ToolOutput:
    require_self_or_roles(caller, a.employee_id, ("manager",), "leave requests")
    emp = get_employee_or_raise(db, a.employee_id, active_required=True)
    if a.leave_type != "sick" and a.start_date < config.today():
        raise ToolError(ErrorCode.INVALID_DATES,
                        f"{a.leave_type} leave cannot start in the past (only sick leave can be backdated).")
    days = (a.end_date - a.start_date).days + 1            # calendar days, as in leave_requests.csv
    clash = db.one("SELECT leave_request_id FROM leave_requests WHERE employee_id = ? "
                   "AND status IN ('pending','approved') AND start_date <= ? AND end_date >= ?",
                   (a.employee_id, a.end_date.isoformat(), a.start_date.isoformat()))
    if clash:
        raise ToolError(ErrorCode.LEAVE_OVERLAP,
                        f"Dates overlap with leave request {clash['leave_request_id']}.",
                        details={"conflicting_request": clash["leave_request_id"]})
    warnings = []
    available = None
    if a.leave_type != "unpaid":
        available = leave_available(db, a.employee_id, a.leave_type)
        if days > available:
            raise ToolError(ErrorCode.INSUFFICIENT_BALANCE,
                            f"Requested {days} day(s) but only {available:g} available "
                            f"({a.leave_type}, after pending requests).",
                            details={"requested_days": days, "available_days": available})
    approver = _pick_approver(db, emp)
    if not approver:
        raise ToolError(ErrorCode.NO_APPROVER, "No active manager available to approve this request.")
    num = a.employee_id[4:]
    seq = db.one("SELECT COUNT(*) AS n FROM leave_requests WHERE employee_id = ?",
                 (a.employee_id,))["n"] + 1
    while db.one("SELECT 1 FROM leave_requests WHERE leave_request_id = ?", (f"LV-{num}-{seq:02d}",)):
        seq += 1
    lv_id = f"LV-{num}-{seq:02d}"
    db.execute("INSERT INTO leave_requests (leave_request_id, employee_id, leave_type, start_date,"
               " end_date, days, status, approver_id) VALUES (?,?,?,?,?,?,'pending',?)",
               (lv_id, a.employee_id, a.leave_type, a.start_date.isoformat(),
                a.end_date.isoformat(), days, approver))
    return ToolOutput(
        data={"leave_request_id": lv_id, "employee_id": a.employee_id, "leave_type": a.leave_type,
              "start_date": a.start_date.isoformat(), "end_date": a.end_date.isoformat(),
              "days": days, "status": "pending", "approver_id": approver,
              "available_before_request": available,
              "available_if_approved": None if available is None else available - days},
        message=f"Leave request {lv_id} submitted for approval by {approver}.",
        warnings=warnings, audit_action="create", evidence=[f"leave_requests:{lv_id}"])
