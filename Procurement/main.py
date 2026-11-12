from agent import ProcurementAgent


def main():
    try:
        agent = ProcurementAgent()

        print("\n========================================")
        print("      SmartERP Procurement Agent")
        print("========================================")
        print("Type 'exit' or 'quit' to close the program.\n")

        while True:
            user_input = input("You: ").strip()
            lines = user_input.splitlines()

            if not user_input:
                continue

            if user_input.lower() in ["exit", "quit"]:
                print("\nAgent: Goodbye!")
                break

            try:
                result = agent.run(user_input)

                print("\nAgent:")
                print(result.get("response", "No response received."))

                tools = result.get("tools_executed", [])

                if tools:
                    print("\nTools executed:")
                    for tool in tools:
                        status = "Success" if tool["success"] else "Failed"
                        print(f"- {tool['tool']}: {status}")

                print()

            except Exception as e:
                print(f"\nError: {e}\n")

    except KeyboardInterrupt:
        print("\n\nAgent: Goodbye!")

    except Exception as e:
        print(f"\nStartup Error: {e}")


if __name__ == "__main__":
    main()