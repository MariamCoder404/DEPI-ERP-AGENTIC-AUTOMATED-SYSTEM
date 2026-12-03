"""Milestone 2 procurement planning and purchase-order draft tools."""

from __future__ import annotations

from datetime import date
from typing import Any

from .milestone_1_tools import _as_bool, _audit, _next_id, _read_csv, _write_csv


OPEN_REQUEST_STATUSES = {"open", "approved"}
ACTIVE_PO_STATUSES = {
    "pending_approval", "approved", "submitted", "ordered", "partially_received"
}


def _supplier_catalog(sku: str) -> list[dict[str, Any]]:
    suppliers = {s["supplier_id"]: s for s in _read_csv("suppliers.csv")}
    product = next((p for p in _read_csv("products.csv") if p["sku"] == sku), None)
    if not product or not _as_bool(product.get("active", "True")):
        return []

    result = []
    for row in _read_csv("supplier_products.csv"):
        supplier = suppliers.get(row.get("supplier_id", ""))
        if (
            row.get("sku") != sku
            or not supplier
            or not _as_bool(supplier.get("active", "True"))
            or not _as_bool(row.get("available"))
        ):
            continue
        result.append({
            "supplier_id": supplier["supplier_id"],
            "supplier_name": supplier["supplier_name"],
            "sku": sku,
            "unit_price": float(row["unit_price"]),
            "moq": int(row["moq"]),
            "lead_time_days": int(row["lead_time_days"]),
            "quality_score": float(row.get("quality_score") or supplier.get("quality_score") or 0),
            "reliability_score": float(supplier.get("reliability_score") or 0),
            "rating": float(supplier.get("rating") or 0),
        })
    return result


def compare_suppliers(sku: str, quantity: int) -> dict[str, Any]:
    """Compare active suppliers with available offers for a product SKU."""
    try:
        qty = int(quantity)
    except (TypeError, ValueError):
        raise ValueError("quantity must be a whole number.")
    if qty <= 0:
        raise ValueError("quantity must be greater than zero.")

    product = next((
        p for p in _read_csv("products.csv")
        if p.get("sku") == sku and _as_bool(p.get("active", "True"))
    ), None)
    if not product:
        raise ValueError(f"Active product '{sku}' was not found.")

    options = _supplier_catalog(sku)
    for option in options:
        option["quantity_eligible"] = qty >= option["moq"]
        option["estimated_total"] = round(qty * option["unit_price"], 2)

    options.sort(key=lambda x: (
        not x["quantity_eligible"],
        x["estimated_total"],
        x["lead_time_days"],
        -x["quality_score"],
        -x["reliability_score"],
    ))
    eligible = [option for option in options if option["quantity_eligible"]]
    return {
        "success": True,
        "sku": sku,
        "product_name": product.get("product_name"),
        "quantity": qty,
        "suppliers": options,
        "eligible_supplier_count": len(eligible),
        "recommended_supplier": eligible[0] if eligible else None,
        "ranking_basis": [
            "Available active supplier offers only",
            "MOQ eligibility",
            "Estimated total price",
            "Delivery lead time",
            "Quality score",
            "Supplier reliability",
        ],
        "message": (
            "Recommendation selected from suppliers whose MOQ is satisfied."
            if eligible else
            "No available supplier offer meets the requested quantity and MOQ."
        ),
    }


def generate_purchase_plan() -> dict[str, Any]:
    """
    Generate suggested purchase quantities.
    Reorder points are summed across warehouses because on-hand/reserved stock
    is also aggregated across those same warehouses.
    """
    requests = _read_csv("purchase_requests.csv")
    demand: dict[str, int] = {}
    request_ids: dict[str, list[str]] = {}
    for row in requests:
        if row.get("status", "").strip().lower() in OPEN_REQUEST_STATUSES:
            sku = row["sku"]
            demand[sku] = demand.get(sku, 0) + int(row["quantity"])
            request_ids.setdefault(sku, []).append(row["purchase_request_id"])

    inventory: dict[str, dict[str, int]] = {}
    for row in _read_csv("inventory_balance.csv"):
        sku = row["sku"]
        current = inventory.setdefault(sku, {"on_hand": 0, "reserved": 0, "reorder_point": 0})
        current["on_hand"] += int(float(row["on_hand_quantity"]))
        current["reserved"] += int(float(row["reserved_quantity"]))
        current["reorder_point"] += int(float(row["reorder_point"]))

    po_headers = {p["po_id"]: p for p in _read_csv("purchase_orders.csv")}
    received: dict[tuple[str, str], int] = {}
    for receipt in _read_csv("goods_receipts.csv"):
        key = (receipt.get("po_id", ""), receipt.get("sku", ""))
        received[key] = received.get(key, 0) + int(float(receipt.get("received_quantity") or 0))

    outstanding: dict[str, int] = {}
    for line in _read_csv("purchase_order_lines.csv"):
        header = po_headers.get(line.get("po_id", ""), {})
        if header.get("status", "").strip().lower() not in ACTIVE_PO_STATUSES:
            continue
        ordered_qty = int(float(line["quantity"]))
        received_qty = received.get((line["po_id"], line["sku"]), 0)
        remaining = max(0, ordered_qty - received_qty)
        outstanding[line["sku"]] = outstanding.get(line["sku"], 0) + remaining

    products = {
        p["sku"]: p for p in _read_csv("products.csv")
        if _as_bool(p.get("active", "True"))
    }

    plan = []
    for sku in sorted(set(demand) | set(inventory)):
        if sku not in products:
            continue
        stock = inventory.get(sku, {"on_hand": 0, "reserved": 0, "reorder_point": 0})
        available = max(0, stock["on_hand"] - stock["reserved"])
        required = demand.get(sku, 0)
        pending = outstanding.get(sku, 0)
        reorder_point = stock["reorder_point"]
        recommended = max(0, required + reorder_point - available - pending)
        if recommended <= 0:
            continue
        plan.append({
            "sku": sku,
            "product_name": products[sku].get("product_name"),
            "open_or_approved_request_quantity": required,
            "request_ids": request_ids.get(sku, []),
            "on_hand_quantity": stock["on_hand"],
            "reserved_quantity": stock["reserved"],
            "available_quantity": available,
            "outstanding_po_quantity": pending,
            "reorder_point": reorder_point,
            "recommended_purchase_quantity": recommended,
        })

    return {
        "success": True,
        "generated_on": date.today().isoformat(),
        "planning_rules": {
            "included_request_statuses": sorted(OPEN_REQUEST_STATUSES),
            "counted_po_statuses": sorted(ACTIVE_PO_STATUSES),
            "received_quantities": "Subtracted from matching active PO lines using goods_receipts.csv",
            "reorder_point_aggregation": "Sum of warehouse reorder points per SKU",
            "formula": "max(0, open/approved request demand + total reorder point - available stock - outstanding PO quantity)",
        },
        "items": plan,
        "item_count": len(plan),
    }


def create_purchase_order_draft(
    supplier_id: str,
    items: list[dict[str, Any]],
    created_by: str = "system",
) -> dict[str, Any]:
    """Create a DRAFT purchase order. It is not approved, submitted, or sent."""
    supplier_id = str(supplier_id).strip()
    if not supplier_id or not items:
        raise ValueError("supplier_id and at least one item are required.")

    supplier = next((
        s for s in _read_csv("suppliers.csv")
        if s.get("supplier_id") == supplier_id
        and _as_bool(s.get("active", "True"))
    ), None)
    if not supplier:
        raise ValueError(f"Active supplier '{supplier_id}' was not found.")

    catalog = {
        row["sku"]: row for row in _read_csv("supplier_products.csv")
        if row.get("supplier_id") == supplier_id and _as_bool(row.get("available"))
    }
    products = {
        p["sku"]: p for p in _read_csv("products.csv")
        if _as_bool(p.get("active", "True"))
    }

    # Validate and combine duplicate SKU lines before writing anything.
    quantities: dict[str, int] = {}
    for item in items:
        sku = str(item.get("sku", "")).strip()
        try:
            quantity = int(item.get("quantity"))
        except (TypeError, ValueError):
            raise ValueError(f"Quantity for '{sku or 'an item'}' must be a whole number.")
        if quantity <= 0:
            raise ValueError(f"Quantity for '{sku}' must be greater than zero.")
        if sku not in catalog or sku not in products:
            raise ValueError(f"Supplier {supplier_id} does not offer active, available product '{sku}'.")
        quantities[sku] = quantities.get(sku, 0) + quantity

    validated_lines = []
    for sku, quantity in quantities.items():
        supplier_item = catalog[sku]
        moq = int(supplier_item["moq"])
        if quantity < moq:
            raise ValueError(f"Quantity for {sku} is below supplier MOQ ({moq}).")
        unit_price = float(supplier_item["unit_price"])
        validated_lines.append({
            "sku": sku,
            "quantity": quantity,
            "unit_price": unit_price,
            "line_total": round(quantity * unit_price, 2),
        })

    headers = _read_csv("purchase_orders.csv")
    po_id = _next_id(headers, "po_id", "PO-")
    new_header = {
        "po_id": po_id,
        "supplier_id": supplier_id,
        "status": "draft",
        "created_at": date.today().isoformat(),
        "approved_by": "",
        "idempotency_key": f"procurement-{po_id.lower()}",
    }

    lines = _read_csv("purchase_order_lines.csv")
    new_lines = []
    for index, line in enumerate(validated_lines, start=1):
        new_lines.append({
            "po_id": po_id,
            "line_number": str(index),
            "sku": line["sku"],
            "quantity": str(line["quantity"]),
            "unit_price": str(line["unit_price"]),
        })

    # Both datasets are validated and prepared before either is changed.
    headers.append(new_header)
    lines.extend(new_lines)
    _write_csv("purchase_orders.csv", headers)
    _write_csv("purchase_order_lines.csv", lines)

    total = round(sum(line["line_total"] for line in validated_lines), 2)
    _audit("create_purchase_order_draft", f"Created draft {po_id}; total={total}", "success", created_by)

    return {
        "success": True,
        "purchase_order": {
            "po_id": po_id,
            "supplier_id": supplier_id,
            "supplier_name": supplier["supplier_name"],
            "status": "draft",
            "created_at": date.today().isoformat(),
            "items": validated_lines,
            "total_amount": total,
        },
        "message": "Draft created only. It has not been approved, submitted, or sent to the supplier.",
    }
