"""HR tools: get_employee, get_payroll_summary, update_employee, assign_department, generate_hr_report."""
import json
import uuid
from collections import defaultdict
from datetime import datetime

from app import config
from app.auth import can_view_department, can_view_employee, can_view_payroll
from app.registry import ToolContext
from app.schemas import (AssignDepartmentInput, CallerContext, ErrorCode, GenerateHrReportInput,
                         GetEmployeeInput, GetPayrollSummaryInput, ToolException, UpdateEmployeeInput)

DENIED = ErrorCode.PERMISSION_DENIED


# ----------------------------- helpers ------------------------------------- #
def _dept_names(ctx: ToolContext) -> dict[str, str]:
    return {d["department_id"]: d["department_name"] for d in ctx.store.read("departments")}


def _public_employee(row: dict, dept_names: dict) -> dict:
    return {
        "employee_id": row["employee_id"],
        "full_name": row["full_name"],
        "email": row["email"],
        "department_id": row["department_id"],
        "department_name": dept_names.get(row["department_id"], "Unknown"),
        "role": row["role"],
        "hire_date": row["hire_date"],
        "active": row["active"] == "True",
    }


def _get_employee_row(ctx: ToolContext, employee_id: str) -> dict:
    row = ctx.store.find("employees", "employee_id", employee_id)
    if not row:
        raise ToolException(ErrorCode.NOT_FOUND, f"Employee {employee_id} was not found.")
    return row


def _avg(values: list[float], nd: int = 2) -> float:
    return round(sum(values) / len(values), nd) if values else 0.0


# ----------------------------- Milestone 1 --------------------------------- #
def get_employee(ctx: ToolContext, caller: CallerContext, a: GetEmployeeInput, dry_run: bool) -> dict:
    names = _dept_names(ctx)

    if a.department_id:                                     # list a department
        if not can_view_department(caller, a.department_id):
            raise ToolException(DENIED, "You can only list employees of your own department "
                                        "(HR can list any department).")
        if a.department_id not in names:
            raise ToolException(ErrorCode.NOT_FOUND, f"Department {a.department_id} was not found.")
        rows = [r for r in ctx.store.read("employees") if r["department_id"] == a.department_id]
        return {"department": names[a.department_id], "count": len(rows),
                "employees": [_public_employee(r, names) for r in rows[:config.MAX_LIST_RESULTS]]}

    target_id = a.employee_id or caller.employee_id         # single employee (default = self)
    if target_id != caller.employee_id and caller.role != "manager":
        raise ToolException(DENIED, "You can only view your own employee record.")
    row = _get_employee_row(ctx, target_id)
    if not can_view_employee(caller, row):
        raise ToolException(DENIED, "You can only view employees of your own department.")
    return {"employee": _public_employee(row, names)}


def get_payroll_summary(ctx: ToolContext, caller: CallerContext, a: GetPayrollSummaryInput, dry_run: bool) -> dict:
    payroll = ctx.store.read("payroll")

    if a.department_id:                                     # department TOTALS only
        if not can_view_department(caller, a.department_id):
            raise ToolException(DENIED, "Department payroll totals are available to that department's "
                                        "manager or HR only.")
        names = _dept_names(ctx)
        if a.department_id not in names:
            raise ToolException(ErrorCode.NOT_FOUND, f"Department {a.department_id} was not found.")
        members = {e["employee_id"] for e in ctx.store.read("employees")
                   if e["department_id"] == a.department_id}
        rows = [p for p in payroll if p["employee_id"] in members]
        period = a.period or max((p["pay_period"] for p in rows), default=None)
        rows = [p for p in rows if p["pay_period"] == period]
        if not rows:
            raise ToolException(ErrorCode.NOT_FOUND, "No payroll records for that department/period.")
        return {"scope": "department", "department": names[a.department_id], "pay_period": period,
                "employees": len(rows),
                "total_base_salary": round(sum(float(p["base_salary"]) for p in rows), 2),
                "total_allowances": round(sum(float(p["allowances"]) for p in rows), 2),
                "total_deductions": round(sum(float(p["deductions"]) for p in rows), 2),
                "total_net_pay": round(sum(float(p["net_pay"]) for p in rows), 2)}

    target_id = a.employee_id or caller.employee_id
    if not can_view_payroll(caller, target_id):
        raise ToolException(DENIED, "Individual payroll is private: you can only view your own payroll.")
    _get_employee_row(ctx, target_id)
    rows = [p for p in payroll if p["employee_id"] == target_id]
    period = a.period or max((p["pay_period"] for p in rows), default=None)
    row = next((p for p in rows if p["pay_period"] == period), None)
    if not row:
        raise ToolException(ErrorCode.NOT_FOUND, f"No payroll record for {target_id}"
                                                 f"{' in ' + a.period if a.period else ''}.")
    return {"scope": "employee", "employee_id": target_id, "pay_period": row["pay_period"],
            "base_salary": float(row["base_salary"]), "allowances": float(row["allowances"]),
            "deductions": float(row["deductions"]), "net_pay": float(row["net_pay"]),
            "status": row["status"]}


# ----------------------------- Milestone 2 --------------------------------- #
def update_employee(ctx: ToolContext, caller: CallerContext, a: UpdateEmployeeInput, dry_run: bool) -> dict:
    target = _get_employee_row(ctx, a.employee_id)
    requested = {"full_name": a.full_name, "email": a.email, "role": a.role,
                 "active": None if a.active is None else str(a.active)}
    changes = {k: {"from": target[k], "to": v} for k, v in requested.items()
               if v is not None and v != target[k]}
    if not changes:
        raise ToolException(ErrorCode.CONFLICT, "Nothing to change: the employee already has these values.")

    if a.employee_id == caller.employee_id and ({"role", "active"} & changes.keys()):
        raise ToolException(DENIED, "You cannot change your own role or active status.")
    if "email" in changes:
        taken = any(e["email"].lower() == a.email.lower() and e["employee_id"] != a.employee_id
                    for e in ctx.store.read("employees"))
        if taken:
            raise ToolException(ErrorCode.CONFLICT, f"Email {a.email} is already used by another employee.")

    summary = f"Update {a.employee_id}: " + ", ".join(
        f"{k} '{c['from']}' -> '{c['to']}'" for k, c in changes.items())
    if dry_run:
        return {"summary": summary, "changes": changes}

    fresh = ctx.store.update_row("employees", "employee_id", a.employee_id,
                                 {k: c["to"] for k, c in changes.items()})
    verified = fresh is not None and all(fresh[k] == c["to"] for k, c in changes.items())
    return {"summary": summary, "changes": changes, "verified": verified}


def assign_department(ctx: ToolContext, caller: CallerContext, a: AssignDepartmentInput, dry_run: bool) -> dict:
    target = _get_employee_row(ctx, a.employee_id)
    names = _dept_names(ctx)
    if a.department_id not in names:
        raise ToolException(ErrorCode.NOT_FOUND, f"Department {a.department_id} was not found.")
    if target["department_id"] == a.department_id:
        raise ToolException(ErrorCode.CONFLICT, f"{a.employee_id} is already in {names[a.department_id]}.")

    summary = (f"Move {a.employee_id} from {names.get(target['department_id'], target['department_id'])} "
               f"to {names[a.department_id]}")
    changes = {"department_id": {"from": target["department_id"], "to": a.department_id}}
    if dry_run:
        return {"summary": summary, "changes": changes}

    fresh = ctx.store.update_row("employees", "employee_id", a.employee_id, {"department_id": a.department_id})
    verified = fresh is not None and fresh["department_id"] == a.department_id
    return {"summary": summary, "changes": changes, "verified": verified}


# ----------------------------- reports ------------------------------------- #
def generate_hr_report(ctx: ToolContext, caller: CallerContext, a: GenerateHrReportInput, dry_run: bool) -> dict:
    names = _dept_names(ctx)
    if a.department_id and a.department_id not in names:
        raise ToolException(ErrorCode.NOT_FOUND, f"Department {a.department_id} was not found.")

    if caller.is_hr:
        dept_filter = a.department_id
    else:                                                   # normal manager -> own department only
        if a.department_id and a.department_id != caller.department_id:
            raise ToolException(DENIED, "You can only generate reports for your own department.")
        if a.report_type == "payroll":
            raise ToolException(DENIED, "Payroll reports are restricted to HR.")
        dept_filter = caller.department_id

    employees = [e for e in ctx.store.read("employees") if not dept_filter or e["department_id"] == dept_filter]
    dept_of = {e["employee_id"]: e["department_id"] for e in employees}
    groups: dict[str, list] = defaultdict(list)             # dept_id -> its employees
    for e in employees:
        groups[e["department_id"]].append(e)

    def per_dept(records: list[dict]) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = defaultdict(list)
        for r in records:
            if r["employee_id"] in dept_of:
                out[dept_of[r["employee_id"]]].append(r)
        return out

    rows = []
    if a.report_type == "headcount":
        for d, emps in sorted(groups.items()):
            rows.append({"department": names[d], "total": len(emps),
                         "active": sum(e["active"] == "True" for e in emps),
                         "employees_by_role": {r: sum(e["role"] == r for e in emps)
                                               for r in ("employee", "manager", "approver")}})
    elif a.report_type == "attendance":
        for d, recs in sorted(per_dept(ctx.store.read("attendance")).items()):
            n = len(recs)
            count = lambda s: sum(r["status"] == s for r in recs)
            rows.append({"department": names[d], "records": n, "present": count("present"),
                         "late": count("late"), "absent": count("absent"), "on_leave": count("leave"),
                         "attendance_rate_pct": round(100 * (count("present") + count("late")) / n, 1) if n else 0,
                         "avg_hours_worked": _avg([float(r["hours_worked"]) for r in recs])})
    elif a.report_type == "leave":
        balances = per_dept(ctx.store.read("leave_balances"))
        requests = per_dept(ctx.store.read("leave_requests"))
        for d in sorted(groups):
            b, rq = balances.get(d, []), requests.get(d, [])
            rows.append({"department": names[d],
                         "avg_annual_balance": _avg([float(x["annual_leave_balance"]) for x in b]),
                         "avg_sick_balance": _avg([float(x["sick_leave_balance"]) for x in b]),
                         "leave_requests": {s: sum(x["status"] == s for x in rq)
                                            for s in ("pending", "approved", "rejected")}})
    elif a.report_type == "payroll":
        payroll = ctx.store.read("payroll")
        period = a.period or max((p["pay_period"] for p in payroll), default=None)
        for d, recs in sorted(per_dept([p for p in payroll if p["pay_period"] == period]).items()):
            rows.append({"department": names[d], "pay_period": period, "employees": len(recs),
                         "total_base_salary": round(sum(float(p["base_salary"]) for p in recs), 2),
                         "total_net_pay": round(sum(float(p["net_pay"]) for p in recs), 2),
                         "avg_net_pay": _avg([float(p["net_pay"]) for p in recs])})
    else:  # performance
        perf = ctx.store.read("performance_metrics")
        period = max((p["period"] for p in perf), default=None)
        for d, recs in sorted(per_dept([p for p in perf if p["period"] == period]).items()):
            rows.append({"department": names[d], "period": period, "employees": len(recs),
                         "avg_tasks_completed": _avg([float(r["tasks_completed"]) for r in recs]),
                         "avg_on_time_rate": _avg([float(r["on_time_rate"]) for r in recs]),
                         "avg_quality_score": _avg([float(r["quality_score"]) for r in recs]),
                         "avg_utilization_rate": _avg([float(r["utilization_rate"]) for r in recs]),
                         "ratings": {g: sum(r["performance_rating"] == g for r in recs) for g in "ABC"}})

    if not rows:
        raise ToolException(ErrorCode.NOT_FOUND, "No data found for this report.")

    scope = names[dept_filter] if dept_filter else "All departments"
    ctx.reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = ctx.reports_dir / f"hr_{a.report_type}_{dept_filter or 'all'}_{stamp}_{uuid.uuid4().hex[:6]}.json"
    report = {"report_type": a.report_type, "scope": scope, "generated_by": caller.employee_id,
              "generated_at": datetime.now().isoformat(timespec="seconds"), "rows": rows}
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return {**report, "report_file": str(path)}
