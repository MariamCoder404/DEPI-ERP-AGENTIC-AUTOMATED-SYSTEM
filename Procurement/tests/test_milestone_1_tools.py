import sys
sys.path.append('Procurement')
from tools.milestone_1_tools import create_supplier, get_supplier_products

def test_create_supplier_import():
    assert callable(create_supplier)
    assert callable(get_supplier_products)
