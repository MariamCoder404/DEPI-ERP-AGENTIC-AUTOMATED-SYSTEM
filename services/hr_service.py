import sys
from config.settings import ROOT_DIR, DATASET_DIR
HR_ROOT = ROOT_DIR / "HR"
if str(HR_ROOT) not in sys.path:
    sys.path.insert(0, str(HR_ROOT))
from app import config
from app.storage import CsvStore
from app.tools import build_registry
config.DATA_DIR = DATASET_DIR
_store = CsvStore(DATASET_DIR)
_registry = build_registry(_store, ROOT_DIR / "output" / "reports")

_EMPLOYEE_PRIVATE_TOOLS = {
    "get_employee", "update_employee", "assign_department",
    "get_payroll_summary", "generate_hr_report",
}

def invoke(tool: str, user=None, employee_id: str | None = None, **args):
    employee_id = (employee_id or (user.employee_id if user else "EMP-001")).upper()
    row = _store.find("employees", "employee_id", employee_id)
    if not row:
        raise ValueError(f"Employee not found: {employee_id}")

    requested_role = (getattr(user, "role", "") or "").strip().lower()
    if tool in _EMPLOYEE_PRIVATE_TOOLS and requested_role not in {"hr", "admin", "system"}:
        raise PermissionError(
            "Access denied: employee records and HR reports are restricted to HR and admin users."
        )

    from app.schemas import CallerContext
    # The HR module models its HR administrator as a manager in the HR department.
    # Elevation is performed only after the integration-level HR/admin gate above.
    if requested_role in {"admin", "system", "hr"}:
        caller_role = "manager"
        caller_department = config.HR_DEPARTMENT_ID
    else:
        caller_role = row["role"]
        caller_department = row["department_id"]
    caller = CallerContext(
        employee_id=row["employee_id"], full_name=row["full_name"],
        role=caller_role, department_id=caller_department
    )
    spec = _registry.get(tool)
    if not spec:
        raise ValueError(f"Unknown HR tool: {tool}")
    result = _registry.execute(tool, args, caller, "integration")
    if not result.ok:
        raise RuntimeError(result.error.message if result.error else "HR tool failed")
    return result.model_dump(mode="json")
