"""calculate_performance_metrics, analyze_workforce_capacity."""
from typing import Optional

from .. import config
from ..core import (DeptId, EmpId, ErrorCode, QuarterPeriod, StrictModel, ToolError, ToolOutput,
                    get_department_or_raise, get_employee_or_raise, require_self_or_roles, tool)

ALL_ROLES = ("employee", "manager", "approver")
AGENT = "Performance & Workforce Agent"


def composite_score(quality: float, on_time: float, tasks: int) -> float:
    w = config.PERF_WEIGHTS
    task_ratio = min(tasks / config.PERF_TASK_TARGET, 1.0)
    return round(w["quality"] * quality + w["on_time"] * 100 * on_time
                 + w["tasks"] * 100 * task_ratio, 2)


def rating_for(score: float) -> str:
    for threshold, letter in config.PERF_RATING_THRESHOLDS:
        if score >= threshold:
            return letter
    return "D"


def latest_perf_period(db) -> Optional[str]:
    return (db.one("SELECT MAX(period) AS p FROM performance_metrics") or {}).get("p")


# ------------------------------------------------------------------ calculate_performance_metrics
class PerformanceInput(StrictModel):
    employee_id: EmpId
    period: Optional[QuarterPeriod] = None      # e.g. 2026-Q3 ; default latest


@tool("calculate_performance_metrics", PerformanceInput, ALL_ROLES, agent=AGENT)
def calculate_performance_metrics(db, caller, a: PerformanceInput) -> ToolOutput:
    require_self_or_roles(caller, a.employee_id, ("manager", "approver"), "performance metrics")
    get_employee_or_raise(db, a.employee_id)
    period = a.period or latest_perf_period(db)
    row = db.one("SELECT * FROM performance_metrics WHERE employee_id = ? AND period = ?",
                 (a.employee_id, period))
    if not row:
        raise ToolError(ErrorCode.NO_DATA, f"No performance metrics for {a.employee_id} in {period}.",
                        status="insufficient_evidence")
    score = composite_score(row["quality_score"], row["on_time_rate"], row["tasks_completed"])
    computed = rating_for(score)
    warnings = []
    if computed != row["performance_rating"]:
        warnings.append(f"Stored rating '{row['performance_rating']}' differs from the rating "
                        f"computed from the metrics ('{computed}'). Review the source data.")
    used = round(row["capacity_hours"] * row["utilization_rate"], 1)
    return ToolOutput(
        data={"employee_id": a.employee_id, "period": period,
              "tasks_completed": row["tasks_completed"], "on_time_rate": row["on_time_rate"],
              "quality_score": row["quality_score"], "composite_score": score,
              "computed_rating": computed, "stored_rating": row["performance_rating"],
              "ratings_match": computed == row["performance_rating"],
              "capacity_hours": row["capacity_hours"], "utilization_rate": row["utilization_rate"],
              "utilized_hours": used,
              "formula": {"weights": config.PERF_WEIGHTS, "task_target": config.PERF_TASK_TARGET}},
        message="Performance metrics calculated.", warnings=warnings,
        evidence=[f"performance_metrics:{a.employee_id}:{period}"])


# ------------------------------------------------------------------ analyze_workforce_capacity
class CapacityInput(StrictModel):
    department_id: Optional[DeptId] = None
    period: Optional[QuarterPeriod] = None


@tool("analyze_workforce_capacity", CapacityInput, ("manager", "approver"), agent=AGENT)
def analyze_workforce_capacity(db, caller, a: CapacityInput) -> ToolOutput:
    if a.department_id:
        get_department_or_raise(db, a.department_id)
    data = workforce_capacity(db, a.period or latest_perf_period(db), a.department_id)
    if data["headcount"] == 0:
        raise ToolError(ErrorCode.NO_DATA, "No capacity data for the selected filters.",
                        status="insufficient_evidence")
    return ToolOutput(data=data, message="Workforce capacity analysed.",
                      evidence=["performance_metrics"])


def workforce_capacity(db, period: Optional[str], department_id: Optional[str]) -> dict:
    sql = ("SELECT p.employee_id, e.department_id, p.capacity_hours, p.utilization_rate "
           "FROM performance_metrics p JOIN employees e ON e.employee_id = p.employee_id "
           "WHERE p.period = ? AND e.active = 1")
    params = [period]
    if department_id:
        sql += " AND e.department_id = ?"
        params.append(department_id)
    rows = db.query(sql + " ORDER BY p.employee_id", params)
    cap = sum(r["capacity_hours"] for r in rows)
    used = sum(r["capacity_hours"] * r["utilization_rate"] for r in rows)
    over = [r["employee_id"] for r in rows if r["utilization_rate"] >= config.OVERLOADED_UTILIZATION]
    under = [r["employee_id"] for r in rows if r["utilization_rate"] < config.UNDERUTILIZED_UTILIZATION]
    return {"period": period, "department_id": department_id, "headcount": len(rows),
            "total_capacity_hours": round(cap, 1), "utilized_hours": round(used, 1),
            "available_hours": round(cap - used, 1),
            "average_utilization": round(used / cap, 4) if cap else None,
            "overloaded_employees": over, "underutilized_employees": under,
            "thresholds": {"overloaded_at_or_above": config.OVERLOADED_UTILIZATION,
                           "underutilized_below": config.UNDERUTILIZED_UTILIZATION}}
