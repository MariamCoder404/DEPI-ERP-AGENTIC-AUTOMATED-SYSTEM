"""Employee Management tools: get_employee, create_employee, update_employee, assign_department."""
from typing import Literal, Optional

from pydantic import Field, model_validator

from .. import config
from ..core import (DeptId, Email, EmpId, ErrorCode, IsoDate, StrictModel, ToolError,
                    ToolOutput, get_department_or_raise, get_employee_or_raise, tool)

ALL_ROLES = ("employee", "manager", "approver")
RoleName = Literal["employee", "manager", "approver"]


def _full(row: dict) -> dict:
    return {k: row[k] for k in ("employee_id", "full_name", "email", "department_id",
                                "department_name", "role", "hire_date", "active")}


def _public(row: dict) -> dict:
    return {k: row[k] for k in ("employee_id", "full_name", "department_id", "department_name")}


# ------------------------------------------------------------------ get_employee
class GetEmployeeInput(StrictModel):
    employee_id: Optional[EmpId] = None
    email: Optional[Email] = None

    @model_validator(mode="after")
    def _exactly_one(self):
        if (self.employee_id is None) == (self.email is None):
            raise ValueError("provide exactly one of employee_id or email")
        return self


@tool("get_employee", GetEmployeeInput, ALL_ROLES)
def get_employee(db, caller, a: GetEmployeeInput) -> ToolOutput:
    if a.employee_id:
        row = get_employee_or_raise(db, a.employee_id)
    else:
        found = db.one("SELECT employee_id FROM employees WHERE lower(email) = ?", (a.email,))
        if not found:
            raise ToolError(ErrorCode.NOT_FOUND, f"No employee with email {a.email}.")
        row = get_employee_or_raise(db, found["employee_id"])
    full_view = row["employee_id"] == caller.user_id or caller.role in ("manager", "approver")
    warnings = [] if row["active"] else ["Employee is inactive."]
    return ToolOutput(
        data={"employee": _full(row) if full_view else _public(row),
              "view": "full" if full_view else "public"},
        message="Employee found.", warnings=warnings,
        evidence=[f"employees:{row['employee_id']}"])


# ------------------------------------------------------------------ create_employee
class CreateEmployeeInput(StrictModel):
    full_name: str = Field(min_length=2, max_length=100)
    email: Email
    department_id: DeptId
    role: RoleName = "employee"
    hire_date: IsoDate

    @model_validator(mode="after")
    def _checks(self):
        if self.hire_date > config.today():
            raise ValueError("hire_date cannot be in the future")
        if any(ord(c) < 32 for c in self.full_name):
            raise ValueError("full_name contains control characters")
        return self


@tool("create_employee", CreateEmployeeInput, config.HR_WRITE_ROLES, write=True)
def create_employee(db, caller, a: CreateEmployeeInput) -> ToolOutput:
    get_department_or_raise(db, a.department_id)
    if db.one("SELECT 1 FROM employees WHERE lower(email) = ?", (a.email,)):
        raise ToolError(ErrorCode.DUPLICATE_RECORD, f"Email {a.email} is already used.")
    last = db.one("SELECT MAX(CAST(SUBSTR(employee_id, 5) AS INTEGER)) AS n FROM employees")["n"] or 0
    new_id = f"EMP-{last + 1:03d}"
    db.execute("INSERT INTO employees (employee_id, full_name, email, department_id, role,"
               " hire_date, active) VALUES (?,?,?,?,?,?,1)",
               (new_id, a.full_name, a.email, a.department_id, a.role, a.hire_date.isoformat()))
    b = config.DEFAULT_LEAVE_BALANCES
    db.execute("INSERT INTO leave_balances (employee_id, annual_leave_balance,"
               " sick_leave_balance, unpaid_leave_balance) VALUES (?,?,?,?)",
               (new_id, b["annual"], b["sick"], b["unpaid"]))
    row = get_employee_or_raise(db, new_id)
    return ToolOutput(data={"employee": _full(row), "leave_balances": b},
                      message=f"Employee {new_id} created.", audit_action="create",
                      evidence=[f"employees:{new_id}"])


# ------------------------------------------------------------------ update_employee
class UpdateEmployeeInput(StrictModel):
    employee_id: EmpId
    full_name: Optional[str] = Field(default=None, min_length=2, max_length=100)
    email: Optional[Email] = None
    role: Optional[RoleName] = None
    active: Optional[bool] = None

    @model_validator(mode="after")
    def _at_least_one(self):
        if all(getattr(self, f) is None for f in ("full_name", "email", "role", "active")):
            raise ValueError("provide at least one field to update "
                             "(full_name, email, role, active); use assign_department for department")
        return self


@tool("update_employee", UpdateEmployeeInput, config.HR_WRITE_ROLES, write=True)
def update_employee(db, caller, a: UpdateEmployeeInput) -> ToolOutput:
    row = get_employee_or_raise(db, a.employee_id)
    wanted = {k: getattr(a, k) for k in ("full_name", "email", "role", "active")
              if getattr(a, k) is not None}
    if not row["active"] and set(wanted) != {"active"}:
        raise ToolError(ErrorCode.EMPLOYEE_INACTIVE,
                        "Employee is inactive; only reactivation (active=true) is allowed.")
    if a.employee_id == caller.user_id and wanted.get("active") is False:
        raise ToolError(ErrorCode.PERMISSION_DENIED, "You cannot deactivate your own account.")
    if "email" in wanted and db.one(
            "SELECT 1 FROM employees WHERE lower(email)=? AND employee_id<>?",
            (wanted["email"], a.employee_id)):
        raise ToolError(ErrorCode.DUPLICATE_RECORD, f"Email {wanted['email']} is already used.")

    changes = {k: {"old": row[k], "new": v} for k, v in wanted.items() if row[k] != v}
    if not changes:
        return ToolOutput(data={"employee": _full(row), "changed": False, "changes": {}},
                          message="No changes - values already match.", audit_action="noop")
    sets = ", ".join(f"{k} = ?" for k in changes)
    vals = [int(c["new"]) if k == "active" else c["new"] for k, c in changes.items()]
    db.execute(f"UPDATE employees SET {sets} WHERE employee_id = ?", (*vals, a.employee_id))
    return ToolOutput(data={"employee": _full(get_employee_or_raise(db, a.employee_id)),
                            "changed": True, "changes": changes},
                      message=f"Employee {a.employee_id} updated.", audit_action="update",
                      evidence=[f"employees:{a.employee_id}"])


# ------------------------------------------------------------------ assign_department
class AssignDepartmentInput(StrictModel):
    employee_id: EmpId
    department_id: DeptId
    reason: Optional[str] = Field(default=None, max_length=300)


@tool("assign_department", AssignDepartmentInput, config.HR_WRITE_ROLES, write=True)
def assign_department(db, caller, a: AssignDepartmentInput) -> ToolOutput:
    row = get_employee_or_raise(db, a.employee_id, active_required=True)
    dept = get_department_or_raise(db, a.department_id)
    if row["department_id"] == a.department_id:
        return ToolOutput(data={"employee_id": a.employee_id, "department_id": a.department_id,
                                "changed": False},
                          message="Employee is already in that department.", audit_action="noop")
    db.execute("UPDATE employees SET department_id = ? WHERE employee_id = ?",
               (a.department_id, a.employee_id))
    return ToolOutput(
        data={"employee_id": a.employee_id, "changed": True,
              "old_department_id": row["department_id"], "new_department_id": a.department_id,
              "new_department_name": dept["department_name"], "reason": a.reason},
        message=f"{a.employee_id} moved to {dept['department_name']}.",
        audit_action=f"{row['department_id']}->{a.department_id}",
        evidence=[f"employees:{a.employee_id}", f"departments:{a.department_id}"])
