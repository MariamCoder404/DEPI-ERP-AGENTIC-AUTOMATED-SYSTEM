from shared.schemas import UserContext
ROLE_TO_DEPARTMENT={"procurement":"procurement","inventory":"inventory","hr":"hr","sales":"sales"}
def authorize(user: UserContext, department: str, write: bool=False) -> bool:
    role=(user.role or '').strip().lower()
    if role in {'admin','system'}: return True
    if role == 'viewer' and write: return False
    return role in {department, f'{department}_manager'} or (role=='manager' and user.department_id==department)
