import pytest
from shared.identity import resolve_user_context
from shared.schemas import UserContext
from services import extended_service
from orchestrator import MasterOrchestrator

def user(eid):
    return resolve_user_context(UserContext(employee_id=eid))

def test_department_names_resolve_from_dataset():
    assert extended_service.resolve_department("Finance") == "DPT-04"
    assert extended_service.resolve_department("Procurement") == "DPT-02"

def test_inventory_manager_can_list_products_and_stock():
    result=extended_service.list_products(user("EMP-015"), in_stock=True)
    assert result["success"] and result["count"] > 0

def test_procurement_manager_can_list_catalog():
    result=extended_service.list_products(user("EMP-020"))
    assert result["count"] == 30

def test_employee_cannot_list_catalog():
    with pytest.raises(PermissionError):
        extended_service.list_products(user("EMP-001"))

def test_employee_can_view_own_leave_balance_only():
    assert extended_service.get_leave_balance(user("EMP-001"))["leave_balance"]["employee_id"]=="EMP-001"
    with pytest.raises(PermissionError):
        extended_service.get_leave_balance(user("EMP-010"),"EMP-004")

def test_finance_manager_can_retrieve_existing_invoice():
    assert extended_service.get_invoice(user("EMP-010"),"INV-027")["invoice"]["invoice_id"]=="INV-027"

def test_non_finance_cannot_retrieve_invoice():
    with pytest.raises(PermissionError):
        extended_service.get_invoice(user("EMP-020"),"INV-027")

def test_hr_manager_can_generate_employee_attendance_report():
    result=extended_service.attendance_report(user("EMP-005"),employee_id="EMP-001")
    assert result["success"] and result["report"]["scope"]=="EMP-001"

def test_hr_manager_can_list_other_department_employees_by_name():
    orch=MasterOrchestrator(client=object())
    result=orch._fast_route("List employees in Finance",user("EMP-005"))
    assert result.success and result.data["data"]["department"]=="Finance"

def test_hr_manager_update_email_validation_and_conflict():
    orch=MasterOrchestrator(client=object())
    result=orch._fast_route("Change email of EMP-002 to employee001@company.com",user("EMP-005"))
    assert not result.success and "already used" in result.message

def test_procurement_policy_title_retrieval():
    orch=MasterOrchestrator(client=object())
    result=orch.execute(__import__("shared.schemas",fromlist=["ToolRequest"]).ToolRequest(
        department="knowledge_document",tool="rag_query",
        arguments={"query":"Supplier Selection Policy"},user=user("EMP-020")))
    assert result.success and result.data["data"]["matched_count"]>0


def test_procurement_manager_can_list_supplier_products_without_supplier_id():
    result=extended_service.list_supplier_products(user("EMP-020"))
    assert result["success"] and result["count"] > 0

def test_inventory_and_procurement_counts_are_available_to_authorized_managers():
    assert extended_service.get_business_counts(user("EMP-015"),"products")["count"] == 30
    assert extended_service.get_business_counts(user("EMP-020"),"purchase_orders")["count"] == 30

def test_finance_manager_cannot_view_other_employee_leave_balance():
    with pytest.raises(PermissionError):
        extended_service.get_leave_balance(user("EMP-010"),"EMP-004")
