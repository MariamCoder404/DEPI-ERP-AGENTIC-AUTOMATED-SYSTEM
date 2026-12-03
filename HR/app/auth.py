"""Authentication (login against employees.csv) + RBAC scope helpers."""
import hmac
from typing import Optional

from app.schemas import CallerContext
from app.storage import CsvStore


def authenticate(store: CsvStore, employee_id: str, email: str) -> Optional[CallerContext]:
    """Demo login: employee id + company email. Replace with real SSO/JWT in production."""
    row = store.find("employees", "employee_id", (employee_id or "").strip().upper())
    if not row or row["active"] != "True":
        return None
    if not hmac.compare_digest(row["email"].lower(), (email or "").strip().lower()):
        return None
    return CallerContext(employee_id=row["employee_id"], full_name=row["full_name"],
                         role=row["role"], department_id=row["department_id"])


def can_view_employee(caller: CallerContext, target: dict) -> bool:
    """Self, HR manager (all), or a manager inside the same department."""
    if target["employee_id"] == caller.employee_id or caller.is_hr:
        return True
    return caller.role == "manager" and target["department_id"] == caller.department_id


def can_view_department(caller: CallerContext, department_id: str) -> bool:
    return caller.is_hr or (caller.role == "manager" and caller.department_id == department_id)


def can_view_payroll(caller: CallerContext, target_employee_id: str) -> bool:
    """Individual payroll is private: only the owner and HR."""
    return target_employee_id == caller.employee_id or caller.is_hr
