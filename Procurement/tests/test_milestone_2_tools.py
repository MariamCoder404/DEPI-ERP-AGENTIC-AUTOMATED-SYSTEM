import sys
sys.path.append('Procurement')
from tools.milestone_2_tools import compare_suppliers, generate_purchase_plan, create_purchase_order_draft

def test_milestone_2_imports():
    assert callable(compare_suppliers)
    assert callable(generate_purchase_plan)
    assert callable(create_purchase_order_draft)
