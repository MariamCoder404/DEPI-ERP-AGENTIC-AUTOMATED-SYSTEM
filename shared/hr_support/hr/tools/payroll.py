"""get_payroll_summary, calculate_payroll."""
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from pydantic import Field

from .. import config
from ..core import (DeptId, EmpId, ErrorCode, PayPeriod, StrictModel, ToolError, ToolOutput,
                    get_department_or_raise, get_employee_or_raise, tool)

ALL_ROLES = ("employee", "manager", "approver")
AGENT = "Payroll Agent"


def _money(x) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def payroll_aggregate(db, period: str, department_id: Optional[str] = None) -> dict:
    """Aggregate only (no per-employee rows) - safe to reuse in reports."""
    sql = ("SELECT p.*, e.department_id FROM payroll p JOIN employees e "
           "ON e.employee_id = p.employee_id WHERE p.pay_period = ?")
    params = [period]
    if department_id:
        sql += " AND e.department_id = ?"
        params.append(department_id)
    rows = db.query(sql, params)
    by_status: dict = {}
    for r in rows:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    n = len(rows)
    tot = lambda k: round(sum(r[k] for r in rows), 2)
    return {"pay_period": period, "department_id": department_id, "employee_count": n,
            "total_base_salary": tot("base_salary"), "total_allowances": tot("allowances"),
            "total_deductions": tot("deductions"), "total_net_pay": tot("net_pay"),
            "average_net_pay": round(tot("net_pay") / n, 2) if n else 0.0,
            "status_breakdown": by_status}


def _latest_period(db) -> Optional[str]:
    return (db.one("SELECT MAX(pay_period) AS p FROM payroll") or {}).get("p")


# ------------------------------------------------------------------ get_payroll_summary
class GetPayrollSummaryInput(StrictModel):
    employee_id: Optional[EmpId] = None
    department_id: Optional[DeptId] = None
    pay_period: Optional[PayPeriod] = None       # default: latest period in the table


@tool("get_payroll_summary", GetPayrollSummaryInput, ALL_ROLES, agent=AGENT)
def get_payroll_summary(db, caller, a: GetPayrollSummaryInput) -> ToolOutput:
    can_see_all = caller.role in config.PAYROLL_VIEW_ROLES
    emp_id = a.employee_id
    if not can_see_all:
        if (emp_id and emp_id != caller.user_id) or a.department_id:
            raise ToolError(ErrorCode.PERMISSION_DENIED, "You may only view your own payroll.")
        emp_id = caller.user_id
    period = a.pay_period or _latest_period(db)
    if not period:
        raise ToolError(ErrorCode.PAYROLL_NOT_FOUND, "No payroll data available.")

    if emp_id:
        get_employee_or_raise(db, emp_id)
        row = db.one("SELECT * FROM payroll WHERE employee_id = ? AND pay_period = ?",
                     (emp_id, period))
        if not row:
            raise ToolError(ErrorCode.PAYROLL_NOT_FOUND,
                            f"No payroll for {emp_id} in {period}.")
        return ToolOutput(data={"scope": "employee", "payroll": row},
                          message="Payroll retrieved.",
                          evidence=[f"payroll:{emp_id}:{period}"])
    if a.department_id:
        get_department_or_raise(db, a.department_id)
    agg = payroll_aggregate(db, period, a.department_id)
    if agg["employee_count"] == 0:
        raise ToolError(ErrorCode.PAYROLL_NOT_FOUND, f"No payroll rows for {period}.")
    data = {"scope": "department" if a.department_id else "company", "summary": agg}
    if not a.department_id:
        depts = db.query("SELECT department_id FROM departments ORDER BY department_id")
        data["by_department"] = [x for x in
                                 (payroll_aggregate(db, period, d["department_id"]) for d in depts)
                                 if x["employee_count"]]
    return ToolOutput(data=data, message="Payroll summary retrieved.",
                      evidence=[f"payroll:{period}"])


# ------------------------------------------------------------------ calculate_payroll
class CalculatePayrollInput(StrictModel):
    employee_id: EmpId
    pay_period: PayPeriod
    bonus: float = Field(default=0, ge=0, le=10_000_000)
    extra_deductions: float = Field(default=0, ge=0, le=10_000_000)
    base_salary: Optional[float] = Field(default=None, gt=0, le=10_000_000)   # override
    persist: bool = False          # False = dry run (nothing written)


@tool("calculate_payroll", CalculatePayrollInput, config.HR_WRITE_ROLES, agent=AGENT, write=True)
def calculate_payroll(db, caller, a: CalculatePayrollInput) -> ToolOutput:
    emp = get_employee_or_raise(db, a.employee_id, active_required=True)
    year, month = int(a.pay_period[:4]), int(a.pay_period[5:])
    t = config.today()
    if (year, month) > (t.year, t.month):
        raise ToolError(ErrorCode.INVALID_PERIOD, "Cannot calculate payroll for a future period.")
    existing = db.one("SELECT * FROM payroll WHERE employee_id = ? AND pay_period = ?",
                      (a.employee_id, a.pay_period))
    warnings = []
    if a.base_salary is not None:
        base = _money(a.base_salary)
    else:
        last = db.one("SELECT base_salary FROM payroll WHERE employee_id = ? AND pay_period <= ? "
                      "ORDER BY pay_period DESC LIMIT 1", (a.employee_id, a.pay_period))
        if not last:
            raise ToolError(ErrorCode.BASE_SALARY_UNKNOWN,
                            "No previous payroll to take base salary from; pass base_salary.")
        base = _money(last["base_salary"])
        warnings.append("base_salary taken from the employee's latest payroll record.")
    allowances = _money(base * Decimal(str(config.ALLOWANCE_RATE))) + _money(a.bonus)
    deductions = _money(base * Decimal(str(config.DEDUCTION_RATE))) + _money(a.extra_deductions)
    net = base + allowances - deductions
    if net < 0:
        raise ToolError(ErrorCode.VALIDATION_ERROR, "Deductions exceed pay; net pay would be negative.",
                        details=[{"field": "extra_deductions", "message": "too large"}])
    result = {"employee_id": a.employee_id, "pay_period": a.pay_period,
              "base_salary": float(base), "allowances": float(allowances),
              "deductions": float(deductions), "net_pay": float(net)}
    if not a.persist:
        return ToolOutput(data={**result, "persisted": False, "status": "dry_run"},
                          message="Payroll calculated (dry run, nothing saved).",
                          warnings=warnings, audit_action="calculate")
    if existing and existing["status"] == "paid":
        raise ToolError(ErrorCode.PAYROLL_ALREADY_PAID,
                        f"Payroll for {a.employee_id} {a.pay_period} is already paid.")
    if existing:
        db.execute("UPDATE payroll SET base_salary=?, allowances=?, deductions=?, net_pay=?, "
                   "status='calculated' WHERE employee_id=? AND pay_period=?",
                   (result["base_salary"], result["allowances"], result["deductions"],
                    result["net_pay"], a.employee_id, a.pay_period))
    else:
        db.execute("INSERT INTO payroll (employee_id, pay_period, base_salary, allowances,"
                   " deductions, net_pay, status) VALUES (?,?,?,?,?,?,'calculated')",
                   (a.employee_id, a.pay_period, result["base_salary"], result["allowances"],
                    result["deductions"], result["net_pay"]))
    warnings.append("Bonus (if any) is included in 'allowances' because payroll has no bonus column.")
    return ToolOutput(data={**result, "persisted": True, "status": "calculated"},
                      message="Payroll calculated and saved.", warnings=warnings,
                      audit_action="update" if existing else "create",
                      evidence=[f"payroll:{a.employee_id}:{a.pay_period}"])
