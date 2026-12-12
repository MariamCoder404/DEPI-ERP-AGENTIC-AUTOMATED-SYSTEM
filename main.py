"""SmartERP terminal interface with dataset-backed demo login."""
import json
import pandas as pd
from getpass import getpass

from orchestrator_workflow import run_workflow
from services.hr_service import authenticate_user


def main():
    print("\nSmartERP Assistant")
    print("Sign in with an employee ID and the matching company email.")
    print("Your role and department are loaded from the employee dataset.")
    employee_id = input("Employee ID: ").strip()
    email = getpass("Company email: ").strip()
    user = authenticate_user(employee_id, email)
    if user is None:
        print("SmartERP> Login failed. Check your employee ID and company email.")
        return

    print(f"SmartERP> Signed in as {user.employee_id} ({user.role}, {user.department_id}).")
    print("Write operations execute immediately when authorized; business approval rules still apply.")
    print("Type EXIT to quit.")

    while True:
        raw = input("\nYou> ").strip()
        if raw.lower() in {"exit", "quit"}:
            print("SmartERP> Goodbye.")
            break
        if not raw:
            print("SmartERP> Please type a request.")
            continue
        result = run_workflow(raw, user=user)
        print(f"\nSmartERP> {result.message}")
        if result.data is not None:
            print("\nSmartERP Results:")
            display_result(result.data)

def display_result(data):
    """Display structured SmartERP results automatically."""

    if data is None:
        print("No data returned.")
        return

    # Handle dictionaries
    if isinstance(data, dict):

        # Display ordinary information separately
        for key, value in data.items():

            if isinstance(value, list) and value:
                if all(isinstance(item, dict) for item in value):
                    print(f"\n{key.replace('_', ' ').title()}:")
                    print(pd.DataFrame(value).to_string(index=False))

                else:
                    print(f"\n{key.replace('_', ' ').title()}:")
                    for item in value:
                        print(f"- {item}")

            elif isinstance(value, dict):
                print(f"\n{key.replace('_', ' ').title()}:")
                display_result(value)

            elif not isinstance(value, list):
                print(f"{key.replace('_', ' ').title()}: {value}")

    # Handle lists directly
    elif isinstance(data, list):

        if data and all(isinstance(item, dict) for item in data):
            print(pd.DataFrame(data).to_string(index=False))
        else:
            for item in data:
                print(item)

    else:
        print(data)
       

if __name__ == "__main__":
    main()
