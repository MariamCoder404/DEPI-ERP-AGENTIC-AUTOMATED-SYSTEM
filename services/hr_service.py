"""Adapter for the original HR registry, with identity derived from employees.csv."""
import sys
from config.settings import ROOT_DIR, DATASET_DIR

HR_ROOT = ROOT_DIR / "HR"
if str(HR_ROOT) not in sys.path:
    sys.path.insert(0, str(HR_ROOT))

from app import config
from app.auth import authenticate
from app.schemas import CallerContext
from app.storage import CsvStore
from app.tools import build_registry
from shared.schemas import UserContext

config.DATA_DIR = DATASET_DIR
_store = CsvStore(DATASET_DIR)
_registry = build_registry(_store, ROOT_DIR / "output" / "reports")


def authenticate_user(employee_id: str, email: str) -> UserContext | None:
    """Validate the demo login and return role/department from the employee record."""
    caller = authenticate(_store, employee_id, email)
    if caller is None:
        return None
    return UserContext(
        employee_id=caller.employee_id,
        role=caller.role,
        department_id=caller.department_id,
    )


def _caller_from_user(user: UserContext | None) -> CallerContext:
    if user is None:
        raise PermissionError("Please sign in before making an HR request.")

    actor_id = (user.employee_id or "").strip().upper()
    supplied_role = (user.role or "").strip().lower()

    # Trusted internal service identity. Ordinary employees cannot gain this
    # identity by writing 'admin' in a prompt; only SYSTEM is accepted here.
    if actor_id == "SYSTEM" and supplied_role in {"admin", "system"}:
        return CallerContext(
            employee_id="SYSTEM",
            full_name="SmartERP System",
            role="manager",
            department_id=config.HR_DEPARTMENT_ID,
        )

    row = _store.find("employees", "employee_id", actor_id)
    if not row or row.get("active") != "True":
        raise PermissionError("A valid active employee identity is required for HR operations.")

    # Always trust the canonical employee record, never the role/department
    # fields that may have been supplied by a caller or an LLM.
    return CallerContext(
        employee_id=row["employee_id"],
        full_name=row["full_name"],
        role=row["role"],
        department_id=row["department_id"],
    )


def invoke(tool: str, user=None, **args):
    """Run a registered HR/PO tool.

    Do not declare employee_id as an adapter parameter: it is a legitimate
    business argument for HR tools and must remain in **args.
    """
    caller = _caller_from_user(user)
    spec = _registry.get(tool)
    if not spec:
        raise ValueError(f"Unknown HR tool: {tool}")

    result = _registry.execute(tool, args, caller, "integration")
    if not result.ok:
        error = result.error
        if error and error.code.value == "PERMISSION_DENIED":
            raise PermissionError(error.message)
        raise ValueError(error.message if error else "HR tool failed")
    return result.model_dump(mode="json")
