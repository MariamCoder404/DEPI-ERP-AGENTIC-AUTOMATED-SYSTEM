"""Procurement adapter with a service-level department authorization check."""
from config.settings import DATASET_DIR
from Procurement.tools import milestone_1_tools as m1, milestone_2_tools as m2
from shared.permissions import authorize

m1.DATA_DIR = DATASET_DIR

_WRITE_PREFIXES = ("create_", "update_", "assign_", "request_", "record_", "accept_")


def invoke(tool: str, user=None, **args):
    if user is None or not authorize(user, "procurement", write=tool.startswith(_WRITE_PREFIXES)):
        raise PermissionError("Access denied: Procurement department manager authorization is required.")
    fn = {
        "create_supplier": m1.create_supplier,
        "get_supplier_products": m1.get_supplier_products,
        "search_products": m1.search_products,
        "create_purchase_request": m1.create_purchase_request,
        "compare_suppliers": m2.compare_suppliers,
        "generate_purchase_plan": m2.generate_purchase_plan,
        "create_purchase_order_draft": m2.create_purchase_order_draft,
    }.get(tool)
    if not fn:
        raise ValueError(f"Unknown Procurement tool: {tool}")
    return fn(**args)
