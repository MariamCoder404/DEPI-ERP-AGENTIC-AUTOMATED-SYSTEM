"""Adapter for the original Sales tools; caller identity is separate from tool args."""
from config.settings import DATASET_DIR
from Sales.tools import sales_tools as st

st.DATA = DATASET_DIR


def invoke(tool: str, user=None, **args):
    actor_id = (getattr(user, "employee_id", None) or "EMP-001").upper()
    caller = st.caller_from_token(f"token-{actor_id}")
    if caller is None:
        raise PermissionError(f"Unknown or inactive Sales caller: {actor_id}")
    agent = "Analytics Agent" if tool == "calculate_revenue_metrics" else "Sales Agent"
    result = st.run_tool(tool, caller, args, agent=agent)
    return result.model_dump(mode="json")
