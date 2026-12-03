"""Run the Employee Management Agent in the terminal.

  python main.py              # login + chat
  python main.py --reset      # no-op compatibility flag; SmartERP now uses the shared root dataset
  python main.py --json       # also print the structured JSON response for every answer
"""
import argparse
import getpass
import shutil
import sys

from app import config
from app.agent import EmployeeManagementAgent, Session
from app.auth import authenticate
from app.llm import GroqLLM, LLMError
from app.storage import CsvStore
from app.tools import build_registry

ICONS = {"success": "OK", "approval_required": "CONFIRM?", "clarification_needed": "?", "denied": "DENIED",
         "refused": "BLOCKED", "cancelled": "CANCELLED", "error": "ERROR"}


def reset_data() -> None:
    print("SmartERP uses the shared root dataset; no department-local reset is performed.")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", help="compatibility flag; shared dataset is not reset by a department")
    parser.add_argument("--json", action="store_true", help="print structured responses")
    args = parser.parse_args()

    if args.reset:
        reset_data()

    try:
        llm = GroqLLM()
    except LLMError as exc:
        print(exc)
        return 1

    store = CsvStore(config.DATA_DIR)
    registry = build_registry(store, config.REPORTS_DIR)
    agent = EmployeeManagementAgent(registry, llm)

    print("=== Smart ERP - Employee Management Agent ===")
    print("Demo logins: EMP-001 (employee) | EMP-005 (HR manager) | EMP-007 (approver) | EMP-020 (Procurement manager)")
    print("Email format: employee001@company.com\n")
    caller = None
    for _ in range(3):
        emp_id = input("Employee ID: ").strip()
        email = getpass.getpass("Email (hidden): ") if sys.stdin.isatty() else input("Email: ")
        caller = authenticate(store, emp_id, email)
        if caller:
            break
        print("Invalid credentials.\n")
    if not caller:
        return 1

    tools = [s.name for s in registry.visible_specs(caller)]
    print(f"\nWelcome {caller.full_name} | role: {caller.role}"
          f"{' (HR)' if caller.is_hr else ''} | tools: {', '.join(tools)}")
    print("Type your request (/exit to quit).\n")

    session = Session()
    while True:
        try:
            text = input("you> ")
        except (EOFError, KeyboardInterrupt):
            break
        if text.strip().lower() in ("/exit", "/quit"):
            break
        resp = agent.handle(caller, session, text)
        print(f"\nagent [{ICONS[resp.status]}]> {resp.message}\n")
        if args.json:
            print(resp.model_dump_json(indent=2), "\n")
    print("Bye.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
