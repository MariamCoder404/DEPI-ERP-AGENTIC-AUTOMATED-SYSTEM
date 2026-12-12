"""Regression tests for the user's SmartERP prompt-command checklist.

All HR writes run against a temporary copy of the CSV dataset.
"""
import shutil
from pathlib import Path

import pytest

from config.settings import DATASET_DIR
from shared.schemas import UserContext, ToolRequest
from shared.identity import resolve_user_context
from shared.permissions import authorize
from services import hr_service
from orchestrator import MasterOrchestrator
from app.storage import CsvStore
from app.tools import build_registry


@pytest.fixture
def isolated_hr(monkeypatch, tmp_path):
    data_dir = tmp_path / "dataset"
    shutil.copytree(DATASET_DIR, data_dir)
    store = CsvStore(data_dir)
    monkeypatch.setattr(hr_service, "_store", store)
    monkeypatch.setattr(hr_service, "_registry", build_registry(store, tmp_path / "reports"))
    return store


def employee(emp_id="EMP-001"):
    rows = {
        "EMP-001": ("employee", "DPT-01"),
        "EMP-005": ("manager", "DPT-05"),
        "EMP-007": ("approver", "DPT-01"),
        "EMP-010": ("manager", "DPT-04"),
        "EMP-014": ("approver", "DPT-02"),
        "EMP-020": ("manager", "DPT-02"),
    }
    role, dept = rows[emp_id]
    return UserContext(employee_id=emp_id, role=role, department_id=dept)


def test_employee_self_service_and_private_data(isolated_hr):
    profile = hr_service.invoke("get_employee", user=employee("EMP-001"))
    assert profile["data"]["employee"]["department_id"] == "DPT-01"
    assert profile["data"]["employee"]["hire_date"] == "2024-10-16"

    payslip = hr_service.invoke("get_payroll_summary", user=employee("EMP-001"), period="2026-10")
    assert payslip["data"]["net_pay"] == 12240.0

    with pytest.raises(ValueError, match="No payroll record"):
        hr_service.invoke("get_payroll_summary", user=employee("EMP-001"), period="2020-01")
    with pytest.raises(PermissionError):
        hr_service.invoke("get_payroll_summary", user=employee("EMP-001"), employee_id="EMP-002")
    with pytest.raises(PermissionError):
        hr_service.invoke("get_employee", user=employee("EMP-001"), department_id="DPT-01")
    with pytest.raises(PermissionError):
        hr_service.invoke("get_supplier", user=employee("EMP-001"), supplier_id="SUP-001")
    with pytest.raises(PermissionError):
        hr_service.invoke("generate_hr_report", user=employee("EMP-001"), report_type="headcount")
    with pytest.raises(PermissionError):
        hr_service.invoke("update_order_status", user=employee("EMP-001"), po_id="PO-006", new_status="approved")
    with pytest.raises(ValueError, match="Unknown HR tool"):
        hr_service.invoke("get_leave_balance", user=employee("EMP-001"), employee_id="EMP-001")


def test_hr_manager_employee_payroll_and_update_operations(isolated_hr):
    hr = employee("EMP-005")
    finance_team = hr_service.invoke("get_employee", user=hr, department_id="DPT-04")
    assert finance_team["data"]["department"] == "Finance"

    department_payroll = hr_service.invoke("get_payroll_summary", user=hr, department_id="DPT-01")
    assert department_payroll["data"]["scope"] == "department"

    individual_payroll = hr_service.invoke("get_payroll_summary", user=hr, employee_id="EMP-003")
    assert individual_payroll["data"]["employee_id"] == "EMP-003"

    renamed = hr_service.invoke("update_employee", user=hr, employee_id="EMP-002", full_name="Sara Ali")
    assert renamed["verified"] is True
    assert isolated_hr.find("employees", "employee_id", "EMP-002")["full_name"] == "Sara Ali"

    changed_role = hr_service.invoke("update_employee", user=hr, employee_id="EMP-004", role="approver")
    assert changed_role["verified"] is True
    with pytest.raises(ValueError):
        hr_service.invoke("update_employee", user=hr, employee_id="EMP-004", role="admin")
    with pytest.raises(ValueError, match="already used"):
        hr_service.invoke("update_employee", user=hr, employee_id="EMP-001", email="employee002@company.com")
    with pytest.raises(ValueError):
        hr_service.invoke("update_employee", user=hr, employee_id="EMP-001", email="not-an-email")
    with pytest.raises(PermissionError, match="own role or active status"):
        hr_service.invoke("update_employee", user=hr, employee_id="EMP-005", active=False)

    moved = hr_service.invoke("assign_department", user=hr, employee_id="EMP-003", department_id="DPT-06")
    assert moved["verified"] is True
    assert isolated_hr.find("employees", "employee_id", "EMP-003")["department_id"] == "DPT-06"
    with pytest.raises(ValueError, match="Department DPT-99 was not found"):
        hr_service.invoke("assign_department", user=hr, employee_id="EMP-003", department_id="DPT-99")

    report = hr_service.invoke("generate_hr_report", user=hr, report_type="performance")
    assert Path(report["data"]["report_file"]).is_file()
    attendance = hr_service.invoke("generate_hr_report", user=hr, report_type="attendance", department_id="DPT-02")
    assert attendance["data"]["scope"] == "Procurement"
    leave = hr_service.invoke("generate_hr_report", user=hr, report_type="leave")
    assert leave["data"]["rows"]


def test_finance_manager_is_limited_to_own_department(isolated_hr):
    finance = employee("EMP-010")
    same_department = hr_service.invoke("get_employee", user=finance, employee_id="EMP-004")
    assert same_department["data"]["employee"]["employee_id"] == "EMP-004"
    with pytest.raises(PermissionError):
        hr_service.invoke("get_employee", user=finance, employee_id="EMP-003")

    totals = hr_service.invoke("get_payroll_summary", user=finance, department_id="DPT-04")
    assert totals["data"]["scope"] == "department"
    with pytest.raises(PermissionError):
        hr_service.invoke("get_payroll_summary", user=finance, employee_id="EMP-004")
    with pytest.raises(PermissionError):
        hr_service.invoke("generate_hr_report", user=finance, report_type="payroll")

    headcount = hr_service.invoke("generate_hr_report", user=finance, report_type="headcount")
    assert headcount["data"]["scope"] == "Finance"
    with pytest.raises(PermissionError):
        hr_service.invoke("update_employee", user=finance, employee_id="EMP-004", full_name="Test User")


def test_approver_purchase_order_transitions_and_segregation(isolated_hr):
    approver = employee("EMP-007")
    pending = hr_service.invoke("get_purchase_order_status", user=approver, status="pending_approval")
    assert pending["data"]["count"] == 6
    supplier_orders = hr_service.invoke("get_purchase_order_status", user=approver, supplier_id="SUP-005")
    assert supplier_orders["data"]["count"] >= 1
    status = hr_service.invoke("get_purchase_order_status", user=approver, po_id="PO-006")
    assert status["data"]["purchase_orders"][0]["status"] == "pending_approval"

    with pytest.raises(PermissionError, match="Segregation of duties"):
        hr_service.invoke("update_order_status", user=approver, po_id="PO-001", new_status="approved")
    approved = hr_service.invoke("update_order_status", user=approver, po_id="PO-006", new_status="approved")
    assert approved["verified"] is True
    assert isolated_hr.find("purchase_orders", "po_id", "PO-006")["status"] == "approved"

    with pytest.raises(ValueError, match="reason is required"):
        hr_service.invoke("update_order_status", user=approver, po_id="PO-018", new_status="rejected")
    rejected = hr_service.invoke("update_order_status", user=approver, po_id="PO-018", new_status="rejected", reason="Over budget")
    assert rejected["verified"] is True
    received = hr_service.invoke("update_order_status", user=approver, po_id="PO-007", new_status="received")
    assert received["verified"] is True

    with pytest.raises(ValueError, match="Cannot move PO-003"):
        hr_service.invoke("update_order_status", user=approver, po_id="PO-003", new_status="approved")
    with pytest.raises(ValueError, match="Cannot move PO-002"):
        hr_service.invoke("update_order_status", user=approver, po_id="PO-002", new_status="approved")
    submitted = hr_service.invoke("update_order_status", user=approver, po_id="PO-002", new_status="pending_approval")
    assert submitted["verified"] is True
    with pytest.raises(PermissionError):
        hr_service.invoke("update_employee", user=approver, employee_id="EMP-001", email="a@b.com")


def test_procurement_manager_authorization_uses_department_ids():
    procurement_manager = employee("EMP-020")
    assert authorize(procurement_manager, "procurement") is True
    assert authorize(procurement_manager, "inventory") is False
    assert authorize(procurement_manager, "procurement", write=True) is True


def test_caller_supplied_role_cannot_escalate_privileges():
    forged = UserContext(employee_id="EMP-001", role="admin", department_id="DPT-05")
    resolved = resolve_user_context(forged)
    assert resolved.role == "employee"
    assert resolved.department_id == "DPT-01"


def test_finance_manager_purchase_order_permissions(isolated_hr):
    finance = employee("EMP-010")
    with pytest.raises(PermissionError):
        hr_service.invoke("get_payroll_summary", user=finance, employee_id="EMP-004")
    with pytest.raises(PermissionError):
        hr_service.invoke("update_employee", user=finance, employee_id="EMP-004", full_name="Test User")
    with pytest.raises(PermissionError):
        hr_service.invoke("update_order_status", user=finance, po_id="PO-002", new_status="pending_approval")
    approved = hr_service.invoke("update_order_status", user=finance, po_id="PO-008", new_status="approved")
    assert approved["verified"] is True


def test_procurement_manager_purchase_order_and_supplier_tools(isolated_hr):
    procurement = employee("EMP-020")
    submitted = hr_service.invoke("update_order_status", user=procurement, po_id="PO-024", new_status="pending_approval")
    assert submitted["verified"] is True
    approved = hr_service.invoke("update_order_status", user=procurement, po_id="PO-013", new_status="approved")
    assert approved["verified"] is True
    supplier_2 = hr_service.invoke("get_supplier", user=procurement, supplier_id="SUP-002")
    supplier_3 = hr_service.invoke("get_supplier", user=procurement, supplier_id="SUP-003")
    assert supplier_2["data"]["count"] == 1
    assert supplier_3["data"]["count"] == 1


def test_terminal_login_uses_employee_record_not_supplied_role(isolated_hr):
    authenticated = hr_service.authenticate_user("EMP-001", "employee001@company.com")
    assert authenticated is not None
    assert authenticated.role == "employee"
    assert authenticated.department_id == "DPT-01"
    assert hr_service.authenticate_user("EMP-001", "wrong@company.com") is None


def test_master_orchestrator_routes_with_resolved_department_permissions(monkeypatch):
    import orchestrator as orch_module
    monkeypatch.setattr(orch_module, "audit_event", lambda *args, **kwargs: None)
    assistant = MasterOrchestrator(client=object())

    procurement_result = assistant.execute(ToolRequest(
        department="procurement",
        tool="compare_suppliers",
        arguments={"sku": "SKU-001", "quantity": 10},
        user=employee("EMP-020"),
    ))
    assert procurement_result.success is True

    finance_denied = assistant.execute(ToolRequest(
        department="procurement",
        tool="compare_suppliers",
        arguments={"sku": "SKU-001", "quantity": 10},
        user=employee("EMP-010"),
    ))
    assert finance_denied.success is False
    assert "Access denied" in finance_denied.message

    self_profile = assistant.execute(ToolRequest(
        department="hr", tool="get_employee", arguments={}, user=employee("EMP-001")
    ))
    assert self_profile.success is True
    assert self_profile.data["data"]["employee"]["employee_id"] == "EMP-001"


def test_requests_without_a_verified_user_are_denied_before_llm():
    assistant = MasterOrchestrator(client=object())
    result = assistant.handle("show all salaries")
    assert result.success is False
    assert "sign in" in result.message.lower()
