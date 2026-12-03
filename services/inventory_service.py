import pandas as pd
from config.settings import DATASET_DIR
from Inventory.inventory.agent import InventoryAgent
def _df(name):
 p=DATASET_DIR/f'{name}.csv'; return pd.read_csv(p) if p.exists() else None
def build_agent():
 return InventoryAgent(sales_history=_df('sales_history'),inventory_balance=_df('inventory_balance'),goods_receipts=_df('goods_receipts'),purchase_order_lines=_df('purchase_order_lines'),supplier_products=_df('supplier_products'))
def invoke(tool: str, user=None, **args): return build_agent().invoke(tool, **args)
