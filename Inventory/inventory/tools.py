"""Inventory tools for the SmartERP project.

All tools accept pandas DataFrames so they can be wired into an existing
FastAPI/database layer without coupling this module to a specific backend.
"""
from __future__ import annotations

from typing import Any
import math
import pandas as pd


class InventoryDataError(ValueError):
    """Raised when required inventory data is missing or malformed."""


def _require(df: pd.DataFrame | None, columns: set[str], name: str) -> pd.DataFrame:
    if df is None:
        raise InventoryDataError(f"{name} data is required")
    missing = columns.difference(df.columns)
    if missing:
        raise InventoryDataError(f"{name} is missing required columns: {', '.join(sorted(missing))}")
    return df.copy()


def _positive_int(value: int, name: str) -> int:
    if isinstance(value, bool) or int(value) != value or value <= 0:
        raise InventoryDataError(f"{name} must be a positive integer")
    return int(value)


def _records(df: pd.DataFrame) -> list[dict[str, Any]]:
    return df.astype(object).where(pd.notna(df), None).to_dict(orient="records")


def forecastproductdemand(
    sales_history: pd.DataFrame,
    forecast_days: int = 30,
    sku: str | None = None,
    warehouse_id: str | None = None,
) -> dict[str, Any]:
    """Forecast units per SKU/warehouse using weekday seasonal averages + trend.

    The method is deliberately transparent and dependency-light. It uses up to
    the latest 365 days, estimates a weekday baseline from the latest 8 weeks,
    and applies a bounded linear trend from the latest 12 weeks.
    """
    horizon = _positive_int(forecast_days, "forecast_days")
    df = _require(sales_history, {"date", "sku", "warehouse_id", "quantity_sold"}, "sales_history")
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["quantity_sold"] = pd.to_numeric(df["quantity_sold"], errors="coerce")
    df = df.dropna(subset=["date", "sku", "warehouse_id", "quantity_sold"])
    if (df["quantity_sold"] < 0).any():
        raise InventoryDataError("quantity_sold cannot contain negative values")
    if sku:
        df = df[df["sku"] == sku]
    if warehouse_id:
        df = df[df["warehouse_id"] == warehouse_id]
    if df.empty:
        raise InventoryDataError("No sales history matches the requested SKU/warehouse")

    results = []
    for (item_sku, wh), group in df.groupby(["sku", "warehouse_id"]):
        group = group.sort_values("date").tail(365).copy()
        last_date = group["date"].max().normalize()
        recent = group[group["date"] >= last_date - pd.Timedelta(days=55)]
        weekday_means = recent.groupby(recent["date"].dt.dayofweek)["quantity_sold"].mean()
        overall = float(recent["quantity_sold"].mean()) if not recent.empty else float(group["quantity_sold"].mean())
        # Trend over the most recent 84 days, expressed as units/day per day.
        trend_window = group[group["date"] >= last_date - pd.Timedelta(days=83)]
        daily = trend_window.groupby("date")["quantity_sold"].sum().sort_index()
        slope = 0.0
        if len(daily) >= 14:
            x = (daily.index - daily.index.min()).days.to_numpy(dtype=float)
            slope = float(pd.Series(daily.to_numpy()).corr(pd.Series(x))) if len(set(x)) > 1 else 0.0
            # Least-squares slope, robustly bounded to avoid unstable extrapolation.
            slope = float(__import__("numpy").polyfit(x, daily.to_numpy(dtype=float), 1)[0])
            slope = max(-overall * 0.03, min(overall * 0.03, slope))
        forecasts = []
        for step in range(1, horizon + 1):
            day = last_date + pd.Timedelta(days=step)
            baseline = float(weekday_means.get(day.dayofweek, overall))
            predicted = max(0.0, baseline + slope * step)
            forecasts.append({"date": day.date().isoformat(), "predicted_quantity": round(predicted, 2)})
        total = sum(x["predicted_quantity"] for x in forecasts)
        residual_std = float(group["quantity_sold"].std(ddof=1)) if len(group) > 1 else 0.0
        results.append({
            "sku": str(item_sku), "warehouse_id": str(wh), "forecast_days": horizon,
            "predicted_total": round(total, 2), "average_daily_demand": round(total / horizon, 2),
            "daily_uncertainty_std": round(residual_std, 2), "method": "weekday_seasonal_average_with_bounded_linear_trend",
            "forecast": forecasts,
        })
    return {"status": "success", "forecast_days": horizon, "count": len(results), "forecasts": results}


def predictstockoutrisk(
    sales_history: pd.DataFrame,
    inventory_balance: pd.DataFrame,
    forecast_days: int = 30,
    sku: str | None = None,
    warehouse_id: str | None = None,
) -> dict[str, Any]:
    """Estimate stockout risk by comparing available stock with forecast demand."""
    inv = _require(inventory_balance, {"sku", "warehouse_id", "on_hand_quantity", "reserved_quantity", "reorder_point"}, "inventory_balance")
    forecast = forecastproductdemand(sales_history, forecast_days, sku, warehouse_id)
    joined = inv.copy()
    for col in ["on_hand_quantity", "reserved_quantity", "reorder_point"]:
        joined[col] = pd.to_numeric(joined[col], errors="coerce").fillna(0)
    lookup = {(r["sku"], r["warehouse_id"]): r for r in joined.to_dict("records")}
    risks = []
    for item in forecast["forecasts"]:
        key = (item["sku"], item["warehouse_id"])
        stock = lookup.get(key)
        if stock is None:
            continue
        available = max(0.0, float(stock["on_hand_quantity"] - stock["reserved_quantity"]))
        demand = float(item["predicted_total"])
        coverage = available / max(float(item["average_daily_demand"]), 1e-9)
        ratio = demand / max(available, 1.0)
        risk = "high" if ratio >= 1 or available <= float(stock["reorder_point"]) * 0.5 else "medium" if ratio >= 0.7 or available <= float(stock["reorder_point"]) else "low"
        risks.append({"sku": key[0], "warehouse_id": key[1], "available_quantity": round(available, 2),
                      "forecast_demand": round(demand, 2), "days_of_stock": round(coverage, 2),
                      "reorder_point": float(stock["reorder_point"]), "stockout_risk": risk})
    return {"status": "success", "forecast_days": forecast_days, "count": len(risks), "risks": risks}


def calculate_available_reserved(inventory_balance: pd.DataFrame, sku: str | None = None,
                                 warehouse_id: str | None = None) -> dict[str, Any]:
    """Return on-hand, reserved, and available quantities per SKU/warehouse."""
    df = _require(inventory_balance, {"sku", "warehouse_id", "on_hand_quantity", "reserved_quantity"}, "inventory_balance")
    if sku:
        df = df[df.sku == sku]
    if warehouse_id:
        df = df[df.warehouse_id == warehouse_id]
    if df.empty:
        return {"status": "success", "count": 0, "items": []}
    for c in ["on_hand_quantity", "reserved_quantity"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
        if df[c].isna().any() or (df[c] < 0).any():
            raise InventoryDataError(f"{c} must contain non-negative numeric values")
    df["available_quantity"] = (df["on_hand_quantity"] - df["reserved_quantity"]).clip(lower=0)
    df["over_reserved"] = df["reserved_quantity"] > df["on_hand_quantity"]
    return {"status": "success", "count": len(df), "items": _records(df[["sku", "warehouse_id", "on_hand_quantity", "reserved_quantity", "available_quantity", "over_reserved"]])}


def get_stock_availability(inventory_balance: pd.DataFrame, sku: str,
                           warehouse_id: str | None = None) -> dict[str, Any]:
    """Check available quantity for one SKU, optionally in one warehouse."""
    if not sku or not str(sku).strip():
        raise InventoryDataError("sku is required")
    result = calculate_available_reserved(inventory_balance, sku=sku, warehouse_id=warehouse_id)
    total_on_hand = sum(float(x["on_hand_quantity"]) for x in result["items"])
    total_reserved = sum(float(x["reserved_quantity"]) for x in result["items"])
    total_available = sum(float(x["available_quantity"]) for x in result["items"])
    return {"status": "success", "sku": sku, "warehouse_id": warehouse_id,
            "on_hand_quantity": total_on_hand, "reserved_quantity": total_reserved,
            "available_quantity": total_available, "by_warehouse": result["items"]}


def optimizereplenishmentplan(
    inventory_balance: pd.DataFrame, sales_history: pd.DataFrame,
    supplier_products: pd.DataFrame | None = None, forecast_days: int = 30,
    target_cover_days: int = 30, sku: str | None = None,
    warehouse_id: str | None = None,
) -> dict[str, Any]:
    """Suggest replenishment quantities from forecast demand and stock position.

    Supplier data is optional. When present, the plan includes the lowest-price
    available supplier meeting its MOQ; supplier negotiation/PO creation remain
    outside this Inventory task.
    """
    cover = _positive_int(target_cover_days, "target_cover_days")
    inv = _require(inventory_balance, {"sku", "warehouse_id", "on_hand_quantity", "reserved_quantity", "reorder_point", "reorder_quantity"}, "inventory_balance")
    forecast = forecastproductdemand(sales_history, forecast_days, sku, warehouse_id)
    suppliers = None
    if supplier_products is not None:
        suppliers = _require(supplier_products, {"supplier_id", "sku", "unit_price", "moq", "lead_time_days", "available"}, "supplier_products")
    rows = []
    for f in forecast["forecasts"]:
        matches = inv[(inv.sku == f["sku"]) & (inv.warehouse_id == f["warehouse_id"])]
        if matches.empty:
            continue
        r = matches.iloc[0]
        on_hand, reserved = float(r.on_hand_quantity), float(r.reserved_quantity)
        available = max(0.0, on_hand - reserved)
        daily = float(f["average_daily_demand"])
        target = daily * cover
        suggested = max(0, math.ceil(target - available))
        reorder_qty = max(0, math.ceil(float(r.reorder_quantity)))
        if available <= float(r.reorder_point):
            suggested = max(suggested, reorder_qty)
        row = {"sku": f["sku"], "warehouse_id": f["warehouse_id"], "available_quantity": round(available, 2),
               "average_daily_demand": round(daily, 2), "target_cover_days": cover,
               "target_stock_quantity": round(target, 2), "suggested_order_quantity": int(suggested),
               "reason": "below_reorder_point" if available <= float(r.reorder_point) else "forecast_coverage"}
        if suppliers is not None:
            candidates = suppliers[(suppliers.sku == f["sku"]) & (suppliers.available.astype(str).str.lower().isin(["true", "1"]))].copy()
            if not candidates.empty:
                candidates["unit_price"] = pd.to_numeric(candidates.unit_price, errors="coerce")
                candidates["moq"] = pd.to_numeric(candidates.moq, errors="coerce").fillna(0)
                candidates = candidates.sort_values(["unit_price", "lead_time_days"])
                best = candidates.iloc[0]
                row["suggested_supplier_id"] = str(best.supplier_id)
                row["supplier_moq"] = int(best.moq)
                row["supplier_unit_price"] = float(best.unit_price)
                row["suggested_order_quantity"] = max(int(row["suggested_order_quantity"]), int(best.moq)) if suggested > 0 else 0
        rows.append(row)
    return {"status": "success", "count": len(rows), "plan": rows}


def track_goods_receipts(goods_receipts: pd.DataFrame, purchase_order_lines: pd.DataFrame,
                         po_id: str | None = None) -> dict[str, Any]:
    """Compare received quantities with ordered quantities for each PO/SKU."""
    receipts = _require(goods_receipts, {"receipt_id", "po_id", "sku", "received_quantity", "received_date", "warehouse_id"}, "goods_receipts")
    lines = _require(purchase_order_lines, {"po_id", "sku", "quantity"}, "purchase_order_lines")
    if po_id:
        receipts, lines = receipts[receipts.po_id == po_id], lines[lines.po_id == po_id]
    receipts["received_quantity"] = pd.to_numeric(receipts.received_quantity, errors="coerce").fillna(0)
    lines["quantity"] = pd.to_numeric(lines.quantity, errors="coerce").fillna(0)
    ordered = lines.groupby(["po_id", "sku"], as_index=False).quantity.sum().rename(columns={"quantity": "ordered_quantity"})
    received = receipts.groupby(["po_id", "sku"], as_index=False).received_quantity.sum()
    merged = ordered.merge(received, on=["po_id", "sku"], how="left").fillna({"received_quantity": 0})
    merged["remaining_quantity"] = (merged.ordered_quantity - merged.received_quantity).clip(lower=0)
    merged["receipt_status"] = merged.apply(lambda x: "not_received" if x.received_quantity == 0 else "complete" if x.received_quantity >= x.ordered_quantity else "partial", axis=1)
    return {"status": "success", "count": len(merged), "receipts": _records(merged)}
