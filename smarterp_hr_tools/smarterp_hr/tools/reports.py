"""generate_hr_report - composes the helper queries of the other HR tools."""
from datetime import timedelta
from typing import Literal, Optional

from pydantic import model_validator

from .. import config
from ..core import (DeptId, IsoDate, PayPeriod, QuarterPeriod, StrictModel, ToolError, ToolOutput,
                    ErrorCode, get_department_or_raise, tool)
from .attendance_leave import attendance_summaries
from .payroll import _latest_period, payroll_aggregate
from .performance import composite_score, latest_perf_period, rating_for, workforce_capacity

AGENT = "Performance & Workforce Agent"
REPORT_TYPES = ("headcount", "attendance", "leave", "payroll", "performance", "executive_summary")


class HRReportInput(StrictModel):
    report_type: Literal["headcount", "attendance", "leave", "payroll", "performance",
                         "executive_summary"]
    department_id: Optional[DeptId] = None
    start_date: Optional[IsoDate] = None      # attendance / leave (default: last 90 days)
    end_date: Optional[IsoDate] = None
    pay_period: Optional[PayPeriod] = None
    perf_period: Optional[QuarterPeriod] = None

    @model_validator(mode="after")
    def _dates(self):
        if bool(self.start_date) != bool(self.end_date):
            raise ValueError("provide both start_date and end_date, or neither")
        if self.start_date and self.end_date < self.start_date:
            raise ValueError("end_date must be on or after start_date")
        return self


def _headcount(db, dept):
    sql, p = ("SELECT d.department_id, d.department_name, e.role, COUNT(*) AS n FROM employees e "
              "JOIN departments d ON d.department_id = e.department_id WHERE e.active = 1"), []
    if dept:
        sql += " AND e.department_id = ?"; p.append(dept)
    rows = db.query(sql + " GROUP BY d.department_id, e.role ORDER BY d.department_id", p)
    by_dept: dict = {}
    for r in rows:
        d = by_dept.setdefault(r["department_id"], {"department_id": r["department_id"],
                               "department_name": r["department_name"], "headcount": 0, "roles": {}})
        d["headcount"] += r["n"]; d["roles"][r["role"]] = r["n"]
    inactive = db.one("SELECT COUNT(*) AS n FROM employees WHERE active = 0" +
                      (" AND department_id = ?" if dept else ""), p)["n"]
    return {"active_headcount": sum(d["headcount"] for d in by_dept.values()),
            "inactive_employees": inactive, "departments": list(by_dept.values())}


def _attendance(db, dept, s, e):
    rows = attendance_summaries(db, s, e, None, dept)
    tot = {k: sum(r[k] for r in rows) for k in ("present", "late", "absent", "leave")}
    worked = tot["present"] + tot["late"]
    tot["attendance_rate"] = round(worked / (worked + tot["absent"]), 4) if worked + tot["absent"] else None
    worst = sorted((r for r in rows if r["attendance_rate"] is not None),
                   key=lambda r: r["attendance_rate"])[:3]
    return {"period": {"start_date": s.isoformat(), "end_date": e.isoformat()},
            "employee_count": len(rows), "totals": tot,
            "lowest_attendance": [{"employee_id": r["employee_id"],
                                   "attendance_rate": r["attendance_rate"]} for r in worst]}


def _leave(db, dept, s, e):
    sql = ("SELECT l.leave_type, l.status, COUNT(*) AS n, SUM(l.days) AS d FROM leave_requests l "
           "JOIN employees e ON e.employee_id = l.employee_id WHERE l.start_date <= ? AND l.end_date >= ?")
    p = [e.isoformat(), s.isoformat()]
    if dept:
        sql += " AND e.department_id = ?"; p.append(dept)
    rows = db.query(sql + " GROUP BY l.leave_type, l.status", p)
    by_status: dict = {}
    for r in rows:
        b = by_status.setdefault(r["status"], {"requests": 0, "days": 0})
        b["requests"] += r["n"]; b["days"] += r["d"]
    return {"period": {"start_date": s.isoformat(), "end_date": e.isoformat()},
            "by_status": by_status, "by_type_and_status": rows}


def _performance(db, dept, period):
    sql = ("SELECT p.* FROM performance_metrics p JOIN employees e ON e.employee_id = p.employee_id "
           "WHERE p.period = ? AND e.active = 1")
    p = [period]
    if dept:
        sql += " AND e.department_id = ?"; p.append(dept)
    rows = db.query(sql, p)
    scored = [(r["employee_id"], composite_score(r["quality_score"], r["on_time_rate"],
                                                 r["tasks_completed"])) for r in rows]
    dist: dict = {}
    for _, sc in scored:
        dist[rating_for(sc)] = dist.get(rating_for(sc), 0) + 1
    scored.sort(key=lambda x: -x[1])
    return {"period": period, "employee_count": len(rows),
            "average_score": round(sum(s for _, s in scored) / len(scored), 2) if scored else None,
            "computed_rating_distribution": dist,
            "top_performers": [{"employee_id": i, "score": s} for i, s in scored[:3]],
            "lowest_performers": [{"employee_id": i, "score": s} for i, s in scored[-3:]] if scored else []}


@tool("generate_hr_report", HRReportInput, ("manager",), agent=AGENT)
def generate_hr_report(db, caller, a: HRReportInput) -> ToolOutput:
    if a.department_id:
        get_department_or_raise(db, a.department_id)
    end = a.end_date or config.today()
    start = a.start_date or (end - timedelta(days=90))
    pay_period = a.pay_period or _latest_period(db)
    perf_period = a.perf_period or latest_perf_period(db)
    builders = {
        "headcount": lambda: _headcount(db, a.department_id),
        "attendance": lambda: _attendance(db, a.department_id, start, end),
        "leave": lambda: _leave(db, a.department_id, start, end),
        "payroll": lambda: payroll_aggregate(db, pay_period, a.department_id),
        "performance": lambda: _performance(db, a.department_id, perf_period),
    }
    wanted = [k for k in builders] if a.report_type == "executive_summary" else [a.report_type]
    sections = {k: builders[k]() for k in wanted}
    if a.report_type == "executive_summary":
        sections["capacity"] = workforce_capacity(db, perf_period, a.department_id)
    warnings = []
    if "payroll" in sections and sections["payroll"]["employee_count"] == 0:
        warnings.append(f"No payroll rows for {pay_period}.")
    if "performance" in sections and sections["performance"]["employee_count"] == 0:
        warnings.append(f"No performance data for {perf_period}.")
    return ToolOutput(
        data={"report_type": a.report_type, "department_id": a.department_id,
              "generated_for": config.today().isoformat(), "sections": sections},
        message=f"{a.report_type} report generated.", warnings=warnings,
        evidence=[f"report:{k}" for k in sections])
