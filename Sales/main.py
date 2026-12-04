"""Terminal entry point for the SmartERP Sales department."""

from getpass import getpass

from tools.sales_tools import caller_from_token
from agent import ask_agent

AGENTS = {"1": "Sales Agent", "2": "Analytics Agent"}


def main() -> None:
    print("\nSmartERP Sales Department")
    print("Enter your employee token (example: token-EMP-001).")
    token = getpass("Token: ").strip()
    caller = caller_from_token(token)
    if caller is None:
        print("Invalid token or inactive employee.")
        return

    print(f"\nWelcome, {caller.employee_id}.")
    print("Choose agent: 1) Sales Agent  2) Analytics Agent")
    choice = input("Agent: ").strip()
    agent_name = AGENTS.get(choice)
    if not agent_name:
        print("Invalid choice.")
        return

    print("Enter your request. Type SEND on a new line to submit, or EXIT to quit.")
    while True:
        lines = []
        while True:
            line = input()
            if line.strip().upper() == "EXIT":
                return
            if line.strip().upper() == "SEND":
                break
            lines.append(line)
        question = "\n".join(lines).strip()
        if not question:
            print("Please enter a request before SEND.")
            continue
        try:
            result = ask_agent(agent_name, caller, question)
            print("\n" + result.model_dump_json(indent=2) + "\n")
        except Exception as exc:
            print(f"Request failed: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
