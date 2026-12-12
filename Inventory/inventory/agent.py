"""Small Inventory Agent adapter that groups Mariam E.'s Inventory tools.

This is framework-neutral by design. Connect these typed callables to the
team's existing agent framework once its interface is agreed.
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Callable, Any
import pandas as pd
from . import tools

@dataclass
class InventoryAgent:
    sales_history: pd.DataFrame
    inventory_balance: pd.DataFrame
    goods_receipts: pd.DataFrame
    purchase_order_lines: pd.DataFrame
    supplier_products: pd.DataFrame | None = None

    def get_tools(self) -> dict[str, Callable[..., dict[str, Any]]]:
        return {
            "forecastproductdemand": lambda **kwargs: tools.forecastproductdemand(self.sales_history, **kwargs),
            "predictstockoutrisk": lambda **kwargs: tools.predictstockoutrisk(self.sales_history, self.inventory_balance, **kwargs),
            "get_stock_availability": lambda **kwargs: tools.get_stock_availability(self.inventory_balance, **kwargs),
            "optimizereplenishmentplan": lambda **kwargs: tools.optimizereplenishmentplan(self.inventory_balance, self.sales_history, self.supplier_products, **kwargs),
            "calculate_available_reserved": lambda **kwargs: tools.calculate_available_reserved(self.inventory_balance, **kwargs),
            "track_goods_receipts": lambda **kwargs: tools.track_goods_receipts(self.goods_receipts, self.purchase_order_lines, **kwargs),
        }

    def invoke(self, tool_name: str, **kwargs: Any) -> dict[str, Any]:
        registered = self.get_tools()
        if tool_name not in registered:
            raise ValueError(f"Unknown Inventory tool: {tool_name}")
        return registered[tool_name](**kwargs)
