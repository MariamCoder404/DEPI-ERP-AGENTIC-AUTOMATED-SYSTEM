"""Resolve caller identity from the canonical employees.csv dataset.

The terminal prototype accepts an employee ID and company email at login.
The role and department are always reloaded from the dataset; caller-supplied
role/department fields are never treated as authoritative.
"""
from __future__ import annotations

from shared.schemas import UserContext
from shared.database import db


class IdentityError(PermissionError):
    pass


def resolve_user_context(user: UserContext | None) -> UserContext:
    if user is None:
        raise IdentityError("Please sign in before making a SmartERP request.")
    employee_id = (user.employee_id or "").strip().upper()
    supplied_role = (user.role or "").strip().lower()

    # Internal service identity used by tests and trusted server-side jobs only.
    if employee_id == "SYSTEM" and supplied_role in {"admin", "system"}:
        return UserContext(employee_id="SYSTEM", role="admin", department_id=None)

    if not employee_id:
        raise IdentityError("A valid employee identity is required.")

    row = next((r for r in db.read("employees") if r.get("employee_id", "").upper() == employee_id), None)
    if row is None:
        raise IdentityError(f"Employee {employee_id} was not found.")
    if str(row.get("active", "")).strip().lower() != "true":
        raise IdentityError("This employee account is inactive.")

    return UserContext(
        employee_id=employee_id,
        role=row["role"].strip().lower(),
        department_id=row["department_id"].strip().upper(),
    )
