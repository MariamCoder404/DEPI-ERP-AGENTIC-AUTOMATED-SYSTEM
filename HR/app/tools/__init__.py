"""Builds the registry with all Mariam M. tools (Milestone 1 + 2)."""
from pathlib import Path

from app.audit import AuditLogger
from app.registry import ToolContext, ToolRegistry, ToolSpec
from app.schemas import (AssignDepartmentInput, GenerateHrReportInput, GetEmployeeInput,
                         GetPayrollSummaryInput, GetPurchaseOrderStatusInput, GetSupplierInput,
                         UpdateEmployeeInput, UpdateOrderStatusInput)
from app.storage import CsvStore
from app.tools import hr, procurement

ALL_ROLES = {"employee", "manager", "approver"}
MGR_APR = {"manager", "approver"}


def build_registry(store: CsvStore, reports_dir: Path) -> ToolRegistry:
    reg = ToolRegistry(ToolContext(store=store, reports_dir=reports_dir), AuditLogger(store))
    S = ToolSpec
    # ---- Milestone 1 (read tools) ----
    reg.register(S("get_employee",
                   "Get an employee profile (name, email, department, role, hire date). "
                   "Omit employee_id to get the caller's own profile. department_id lists a department.",
                   GetEmployeeInput, hr.get_employee, ALL_ROLES))
    reg.register(S("get_supplier",
                   "Look up suppliers by supplier_id or by part of the name (rating, reliability, quality, lead time).",
                   GetSupplierInput, procurement.get_supplier, MGR_APR))
    reg.register(S("get_purchase_order_status",
                   "Get purchase order status, total amount, approval info. Search by po_id, status or supplier_id.",
                   GetPurchaseOrderStatusInput, procurement.get_purchase_order_status, MGR_APR))
    reg.register(S("get_payroll_summary",
                   "Get payroll (base salary, allowances, deductions, net pay). Omit employee_id for the caller's own "
                   "payroll. department_id returns department totals only.",
                   GetPayrollSummaryInput, hr.get_payroll_summary, ALL_ROLES))
    # ---- Milestone 2 (write tools + report) ----
    reg.register(S("update_employee",
                   "HR only. Update an employee's full_name, email, role or active status.",
                   UpdateEmployeeInput, hr.update_employee, {"manager"}, hr_only=True, is_write=True))
    reg.register(S("assign_department",
                   "HR only. Move an employee to another department.",
                   AssignDepartmentInput, hr.assign_department, {"manager"}, hr_only=True, is_write=True))
    reg.register(S("update_order_status",
                   "Change a purchase order status: draft->pending_approval, pending_approval->approved/rejected, "
                   "approved->received, draft->rejected. A reason is required when rejecting.",
                   UpdateOrderStatusInput, procurement.update_order_status, MGR_APR, is_write=True))
    reg.register(S("generate_hr_report",
                   "Generate an HR report file: headcount, attendance, leave, payroll (HR only) or performance.",
                   GenerateHrReportInput, hr.generate_hr_report, {"manager"}))
    return reg
