"""Streamlit Inventory dashboard for demand forecasts and stockout risk."""
from pathlib import Path
import pandas as pd
import streamlit as st
import plotly.express as px
from inventory.tools import forecastproductdemand, predictstockoutrisk, optimizereplenishmentplan, track_goods_receipts

DATA = Path(__file__).parent / "data"

def load(name: str) -> pd.DataFrame:
    path = DATA / f"{name}.csv"
    if not path.exists():
        st.error(f"Missing data file: {path}")
        st.stop()
    return pd.read_csv(path)

st.set_page_config(page_title="SmartERP | Inventory", page_icon="📦", layout="wide")
st.title("Inventory Intelligence")
st.caption("Demand forecasting · Stockout risk · Replenishment · Goods receipts")
sales = load("sales_history")
stock = load("inventory_balance")
products = load("products")
suppliers = load("supplier_products")
receipts = load("goods_receipts")
po_lines = load("purchase_order_lines")

with st.sidebar:
    st.header("Filters")
    sku_options = ["All products"] + sorted(sales.sku.unique().tolist())
    selected_sku = st.selectbox("Product SKU", sku_options)
    wh_options = ["All warehouses"] + sorted(sales.warehouse_id.unique().tolist())
    selected_wh = st.selectbox("Warehouse", wh_options)
    horizon = st.slider("Forecast horizon (days)", 7, 90, 30)
    coverage = st.slider("Target stock coverage (days)", 7, 90, 30)
sku = None if selected_sku == "All products" else selected_sku
wh = None if selected_wh == "All warehouses" else selected_wh

forecast = forecastproductdemand(sales, horizon, sku, wh)["forecasts"]
risk = predictstockoutrisk(sales, stock, horizon, sku, wh)["risks"]
plan = optimizereplenishmentplan(stock, sales, suppliers, horizon, coverage, sku, wh)["plan"]
receipt_status = track_goods_receipts(receipts, po_lines)["receipts"]

forecast_df = pd.DataFrame([{"SKU": x["sku"], "Warehouse": x["warehouse_id"], "Forecast demand": x["predicted_total"], "Avg/day": x["average_daily_demand"]} for x in forecast])
risk_df = pd.DataFrame(risk)
plan_df = pd.DataFrame(plan)
receipt_df = pd.DataFrame(receipt_status)

c1, c2, c3, c4 = st.columns(4)
c1.metric("Products / warehouses", len(forecast_df))
c2.metric("High stockout risk", int((risk_df.stockout_risk == "high").sum()) if not risk_df.empty else 0)
c3.metric("Items to replenish", int((plan_df.suggested_order_quantity > 0).sum()) if not plan_df.empty else 0)
c4.metric("Open receipt lines", int((receipt_df.receipt_status != "complete").sum()) if not receipt_df.empty else 0)

left, right = st.columns(2)
with left:
    st.subheader("Forecast demand")
    if not forecast_df.empty:
        st.plotly_chart(px.bar(forecast_df, x="SKU", y="Forecast demand", color="Warehouse", barmode="group"), use_container_width=True)
    else: st.info("No forecast data for these filters.")
with right:
    st.subheader("Stockout risk")
    if not risk_df.empty:
        st.plotly_chart(px.histogram(risk_df, x="stockout_risk", color="stockout_risk", category_orders={"stockout_risk": ["low", "medium", "high"]}), use_container_width=True)
    else: st.info("No stock risk data for these filters.")

st.subheader("Stockout risk details")
if not risk_df.empty:
    st.dataframe(risk_df, use_container_width=True, hide_index=True)
st.subheader("Recommended replenishment")
if not plan_df.empty:
    st.dataframe(plan_df, use_container_width=True, hide_index=True)
st.subheader("Goods receipt tracking")
if not receipt_df.empty:
    st.dataframe(receipt_df, use_container_width=True, hide_index=True)
