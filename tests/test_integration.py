from orchestrator import orchestrator
from shared.schemas import ToolRequest, UserContext

def test_procurement_service_smoke():
    result=orchestrator.execute(ToolRequest(department='procurement',tool='search_products',arguments={'query':'monitor'},user=UserContext(employee_id='SYSTEM', role='admin')))
    assert result.success

def test_inventory_service_smoke():
    result=orchestrator.execute(ToolRequest(department='inventory',tool='get_stock_availability',arguments={'sku':'SKU-001'},user=UserContext(employee_id='SYSTEM', role='admin')))
    assert result.success

def test_hr_service_smoke():
    result=orchestrator.execute(ToolRequest(department='hr',tool='get_employee',arguments={'employee_id':'EMP-001'},user=UserContext(employee_id='SYSTEM', role='admin')))
    assert result.success

def test_sales_service_rejects_unknown_tool_cleanly():
    result=orchestrator.execute(ToolRequest(department='sales',tool='not_a_tool',arguments={},user=UserContext(employee_id='SYSTEM', role='admin')))
    assert not result.success
