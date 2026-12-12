import pandas as pd
import pytest
from Inventory.inventory.tools import (
    InventoryDataError, forecastproductdemand, predictstockoutrisk,
    get_stock_availability, optimizereplenishmentplan,
    calculate_available_reserved, track_goods_receipts,
)

@pytest.fixture
def sales():
    dates = pd.date_range("2026-01-01", periods=100, freq="D")
    return pd.DataFrame({"date": dates, "sku": "SKU-X", "warehouse_id": "WH-1",
                         "quantity_sold": [10 + (d.weekday() == 0) for d in dates]})

@pytest.fixture
def stock():
    return pd.DataFrame([{"sku":"SKU-X", "warehouse_id":"WH-1", "on_hand_quantity":100,
                          "reserved_quantity":20, "reorder_point":30, "reorder_quantity":50}])

def test_forecast_returns_requested_horizon(sales):
    result = forecastproductdemand(sales, forecast_days=14)
    assert result["status"] == "success"
    assert len(result["forecasts"][0]["forecast"]) == 14
    assert result["forecasts"][0]["predicted_total"] >= 0

def test_forecast_rejects_invalid_horizon(sales):
    with pytest.raises(InventoryDataError):
        forecastproductdemand(sales, forecast_days=0)

def test_available_reserved(stock):
    item = calculate_available_reserved(stock)["items"][0]
    assert item["available_quantity"] == 80
    assert item["over_reserved"] is False

def test_stock_availability(stock):
    result = get_stock_availability(stock, "SKU-X")
    assert result["available_quantity"] == 80

def test_stockout_risk(sales, stock):
    result = predictstockoutrisk(sales, stock, forecast_days=30)
    assert result["count"] == 1
    assert result["risks"][0]["stockout_risk"] in {"low", "medium", "high"}

def test_replenishment_plan(sales, stock):
    result = optimizereplenishmentplan(stock, sales, forecast_days=30, target_cover_days=30)
    assert result["count"] == 1
    assert result["plan"][0]["suggested_order_quantity"] >= 0

def test_goods_receipts():
    receipts = pd.DataFrame([{"receipt_id":"GR1", "po_id":"PO1", "sku":"SKU-X", "received_quantity":40,
                              "received_date":"2026-01-02", "warehouse_id":"WH-1"}])
    lines = pd.DataFrame([{"po_id":"PO1", "sku":"SKU-X", "quantity":100}])
    item = track_goods_receipts(receipts, lines)["receipts"][0]
    assert item["remaining_quantity"] == 60
    assert item["receipt_status"] == "partial"
