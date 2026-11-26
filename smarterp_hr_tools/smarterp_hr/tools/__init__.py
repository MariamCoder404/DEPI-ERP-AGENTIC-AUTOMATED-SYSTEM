from .attendance_leave import calculate_attendance_summary, submit_leave_request
from .employees import assign_department, create_employee, get_employee, update_employee
from .payroll import calculate_payroll, get_payroll_summary
from .performance import analyze_workforce_capacity, calculate_performance_metrics
from .reports import generate_hr_report
from .suppliers_orders import get_purchase_order_status, get_supplier, update_order_status

TOOLS = {f.tool_name: f for f in (
    # Milestone 1
    get_employee, get_supplier, get_purchase_order_status, get_payroll_summary,
    # Milestone 2
    update_employee, assign_department, update_order_status, generate_hr_report,
    # Previously-unassigned HR tools
    create_employee, calculate_attendance_summary, submit_leave_request,
    calculate_payroll, calculate_performance_metrics, analyze_workforce_capacity)}


def tool_catalog() -> list:
    """Name + allowed roles + JSON input schema for every tool (feed this to your agents)."""
    return [{"name": n, "allowed_roles": list(f.roles), "agent": f.agent,
             "input_schema": f.input_schema} for n, f in TOOLS.items()]
