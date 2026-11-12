"""Business constants in ONE place (change here, not inside tools).

Values marked (data) were inferred from the SmartERP dataset;
values marked (assumption) should be confirmed with the team.
"""
import os
from datetime import date

PO_MANAGER_APPROVAL_LIMIT = 50_000      # POL-001: POs above this need a *manager* (data)
ALLOWANCE_RATE = 0.10                   # payroll.csv: allowances = 10% of base (data)
DEDUCTION_RATE = 0.08                   # payroll.csv: deductions = 8% of base (data)
STANDARD_DAILY_HOURS = 8                # attendance.csv: present = 8h (data)

DEFAULT_LEAVE_BALANCES = {"annual": 21, "sick": 15, "unpaid": 0}   # max seen in data (assumption)
MAX_LEAVE_SPAN_DAYS = 60                                            # (assumption)

# performance (assumption): stored ratings in the CSV do not follow the metrics,
# so calculate_performance_metrics computes its own score and reports both.
PERF_WEIGHTS = {"quality": 0.4, "on_time": 0.3, "tasks": 0.3}
PERF_TASK_TARGET = 40
PERF_RATING_THRESHOLDS = [(85, "A"), (75, "B"), (65, "C")]          # else "D"

OVERLOADED_UTILIZATION = 0.95           # (assumption)
UNDERUTILIZED_UTILIZATION = 0.70        # (assumption)

HR_WRITE_ROLES = ("manager",)           # who may create/update/assign/calc payroll (assumption)
PAYROLL_VIEW_ROLES = ("manager",)       # others see only their own payroll (assumption)


def today() -> date:
    """Injectable clock. Tests set SMARTERP_TODAY=YYYY-MM-DD."""
    v = os.environ.get("SMARTERP_TODAY")
    return date.fromisoformat(v) if v else date.today()
