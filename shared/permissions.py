"""Department-level authorization using canonical department IDs."""
from shared.schemas import UserContext

DEPARTMENT_IDS = {
    "sales": "DPT-01",
    "procurement": "DPT-02",
    "inventory": "DPT-03",
    "finance": "DPT-04",
    "hr": "DPT-05",
    "human resources": "DPT-05",
    "operations": "DPT-06",
}


def authorize(user: UserContext, department: str, write: bool = False) -> bool:
    role = (user.role or "").strip().lower()
    dept = (department or "").strip().lower()
    department_id = DEPARTMENT_IDS.get(dept, department if str(department).upper().startswith("DPT-") else None)

    if role in {"admin", "system"} and user.employee_id == "SYSTEM":
        return True
    if role == "viewer":
        return not write

    # The dataset uses generic role='manager'; the department ID establishes
    # which department that manager controls.
    if role == "manager" and department_id and user.department_id == department_id:
        return True

    # Backwards-compatible explicit department role names, if a deployment uses them.
    if role in {dept, f"{dept}_manager"}:
        return True

    return False
