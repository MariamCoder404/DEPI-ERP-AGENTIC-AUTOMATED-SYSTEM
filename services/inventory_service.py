"""Inventory adapter with a service-level department authorization check."""
from config.settings import DATASET_DIR
from Inventory.inventory.agent import InventoryAgent
from shared.permissions import authorize
import pandas as pd


def _df(name):
    path = DATASET_DIR / f"{name}.csv"
    return pd.read_csv(path) if path.exists() else None


def build_agent():
    return InventoryAgent(
        sales_history=_df("sales_history"),
        inventory_balance=_df("inventory_balance"),
        goods_receipts=_df("goods_receipts"),
        purchase_order_lines=_df("purchase_order_lines"),
        supplier_products=_df("supplier_products"),
    )


def invoke(tool: str, user=None, **args):
    if user is None or not authorize(user, "inventory"):
        raise PermissionError("Access denied: Inventory department manager authorization is required.")
    return build_agent().invoke(tool, **args)
