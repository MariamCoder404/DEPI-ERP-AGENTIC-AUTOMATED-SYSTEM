from config.settings import DATASET_DIR
from Sales.tools import sales_tools as st
st.DATA=DATASET_DIR
def invoke(tool: str, user=None, employee_id: str | None=None, **args):
    employee_id=(employee_id or (user.employee_id if user else 'EMP-001')).upper()
    caller=st.caller_from_token(f'token-{employee_id}')
    if caller is None: raise ValueError(f'Unknown or inactive Sales caller: {employee_id}')
    agent='Analytics Agent' if tool=='calculate_revenue_metrics' else 'Sales Agent'
    result=st.run_tool(tool,caller,args,agent=agent)
    return result.model_dump(mode='json')
