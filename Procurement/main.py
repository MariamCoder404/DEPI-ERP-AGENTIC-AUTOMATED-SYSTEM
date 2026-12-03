"""Terminal entry point for the SmartERP Procurement Agent."""

from agent import ProcurementAgent


def read_multiline_message() -> str | None:
    """Read lines until SEND. Return None when the user requests exit."""
    print("You (write your request; type SEND on a separate line to submit):")
    lines: list[str] = []

    while True:
        try:
            line = input()
        except EOFError:
            return None

        if not lines and line.strip().lower() in {"exit", "quit"}:
            return None
        if line.strip().upper() == "SEND":
            return "\n".join(lines).strip()
        lines.append(line)


def main() -> None:
    try:
        agent = ProcurementAgent()
        print("\n" + "=" * 52)
        print("             SmartERP Procurement Agent")
        print("=" * 52)
        print(f"Model: {agent.model}")
        print("Write a multi-line request and type SEND to submit.")
        print("Type exit or quit before entering a message to close.\n")

        while True:
            user_message = read_multiline_message()
            if user_message is None:
                print("\nAgent: Goodbye!")
                break
            if not user_message:
                print("\nPlease enter a message before submitting.\n")
                continue

            try:
                result = agent.run(user_message)
                print("\nAgent:")
                print(result.get("response", "No response received."))

                tools = result.get("tools_executed", [])
                if tools:
                    print("\nTools executed:")
                    for item in tools:
                        status = "Success" if item.get("success") else "Failed"
                        print(f"- {item.get('tool', 'unknown')}: {status}")

                if not result.get("success", False):
                    print("\nRequest completed with one or more issues. Review the response above.")
                print("\n" + "-" * 52 + "\n")

            except Exception as exc:
                print(f"\nRequest Error: {exc}\n")

    except KeyboardInterrupt:
        print("\n\nAgent: Goodbye!")
    except Exception as exc:
        print(f"\nStartup Error: {exc}")


if __name__ == "__main__":
    main()
