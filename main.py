"""SmartERP natural-language terminal interface."""
import json
from shared.schemas import UserContext
from orchestrator_workflow import run_workflow


def _confirm(prompt: str) -> bool:
    answer = input(f"\n[CONFIRMATION REQUIRED] {prompt}\nType YES to continue: ").strip()
    return answer == "YES"


def main():
    print("\nSmartERP Assistant")
    print("Describe what you need in normal language. SmartERP can coordinate multiple departments.")
    print("Type EXIT to quit. Write operations require explicit confirmation.")
    employee_id = input("Employee ID [EMP-001]: ").strip() or "EMP-001"
    role = input("Role [admin]: ").strip() or "admin"
    department_id = input("Department ID [leave blank]: ").strip() or None
    user = UserContext(employee_id=employee_id, role=role, department_id=department_id)
    while True:
        raw = input("\nYou> ").strip()
        if raw.lower() in {"exit", "quit"}:
            print("SmartERP> Goodbye.")
            break
        if not raw:
            continue
        result = run_workflow(raw, user=user, confirm_callback=_confirm)
        print(f"\nSmartERP> {result.message}")
       
if __name__ == "__main__":
    main()
