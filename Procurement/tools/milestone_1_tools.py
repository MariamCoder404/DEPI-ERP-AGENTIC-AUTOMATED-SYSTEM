"""Milestone 1 procurement tools backed by the supplied CSV dataset."""

from __future__ import annotations

import csv
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parents[1] / "dataset"


def _read_csv(filename: str) -> list[dict[str, str]]:
    path = DATA_DIR / filename

    if not path.exists():
        raise FileNotFoundError(
            f"Dataset file not found: {path}. Add the CSV dataset folder first."
        )

    with path.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def _write_csv(
    filename: str,
    rows: list[dict[str, Any]],
    fieldnames: list[str]
) -> None:

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / filename

    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames,
            extrasaction="ignore"
        )

        writer.writeheader()
        writer.writerows(rows)


def _next_id(
    rows: list[dict[str, str]],
    key: str,
    prefix: str,
    width: int = 3
) -> str:

    numbers = []

    for row in rows:
        value = row.get(key, "")

        if value.startswith(prefix):
            suffix = value[len(prefix):]

            if suffix.isdigit():
                numbers.append(int(suffix))

    return f"{prefix}{max(numbers, default=0) + 1:0{width}d}"


def _as_bool(value: Any) -> bool:
    return str(value).strip().lower() in {
        "true", "1", "yes", "y"
    }


def _positive_number(value: Any, field: str) -> float:
    try:
        number = float(value)

    except (TypeError, ValueError):
        raise ValueError(f"{field} must be a number.")

    if number <= 0:
        raise ValueError(f"{field} must be greater than zero.")

    return number


def _audit(
    tool: str,
    action: str,
    outcome: str,
    actor: str = "system"
) -> None:

    """Append a lightweight audit event."""

    filename = "audit_events.csv"

    fields = [
        "event_id",
        "correlation_id",
        "actor",
        "agent",
        "tool",
        "action",
        "timestamp",
        "outcome"
    ]

    try:
        rows = _read_csv(filename)

    except FileNotFoundError:
        rows = []

    rows.append({
        "event_id": _next_id(rows, "event_id", "EVT-"),
        "correlation_id": f"corr-{uuid.uuid4().hex[:12]}",
        "actor": actor,
        "agent": "Procurement Agent",
        "tool": tool,
        "action": action,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "outcome": outcome,
    })

    _write_csv(filename, rows, fields)


# ==========================================
# TOOL 1: CREATE SUPPLIER
# ==========================================

def create_supplier(
    supplier_name: str,
    country: str,
    rating: float = 0,
    reliability_score: float = 0,
    quality_score: float = 0,
) -> dict[str, Any]:

    """Create a supplier record."""

    name = supplier_name.strip()
    country = country.strip()

    if not name or not country:
        raise ValueError(
            "supplier_name and country are required."
        )

    rating = float(rating)
    reliability_score = float(reliability_score)
    quality_score = float(quality_score)

    if not 0 <= rating <= 5:
        raise ValueError(
            "rating must be between 0 and 5."
        )

    if not 0 <= reliability_score <= 1:
        raise ValueError(
            "reliability_score must be between 0 and 1."
        )

    if not 0 <= quality_score <= 1:
        raise ValueError(
            "quality_score must be between 0 and 1."
        )

    rows = _read_csv("suppliers.csv")

    if any(
        row["supplier_name"].strip().casefold() == name.casefold()
        for row in rows
    ):
        raise ValueError(
            "A supplier with this name already exists."
        )

    supplier_id = _next_id(
        rows,
        "supplier_id",
        "SUP-"
    )

    record = {
        "supplier_id": supplier_id,
        "supplier_name": name,
        "country": country,
        "rating": str(rating),
        "reliability_score": str(reliability_score),
        "quality_score": str(quality_score),
        "active": "True",
    }

    rows.append(record)

    _write_csv(
        "suppliers.csv",
        rows,
        list(record.keys())
    )

    _audit(
        "create_supplier",
        f"Created supplier {supplier_id}",
        "success"
    )

    return {
        "success": True,
        "supplier": record
    }


# ==========================================
# TOOL 2: GET SUPPLIER PRODUCTS
# ==========================================

def get_supplier_products(
    supplier_id: str
) -> dict[str, Any]:

    """Return a supplier's catalog."""

    suppliers = _read_csv("suppliers.csv")

    supplier = next(
        (
            s for s in suppliers
            if s["supplier_id"] == supplier_id
        ),
        None
    )

    if not supplier:
        raise ValueError(
            f"Supplier {supplier_id} was not found."
        )

    if not _as_bool(supplier.get("active", "True")):
        raise ValueError(
            f"Supplier {supplier_id} is inactive."
        )

    products = {
        p["sku"]: p
        for p in _read_csv("products.csv")
    }

    catalog = []

    for item in _read_csv("supplier_products.csv"):

        if item["supplier_id"] != supplier_id:
            continue

        product = products.get(item["sku"], {})

        catalog.append({
            "sku": item["sku"],
            "product_name": product.get("product_name"),
            "unit": product.get("unit"),
            "unit_price": float(item["unit_price"]),
            "moq": int(item["moq"]),
            "lead_time_days": int(item["lead_time_days"]),
            "quality_score": float(item["quality_score"]),
            "available": _as_bool(item["available"]),
        })

    return {
        "success": True,
        "supplier_id": supplier_id,
        "supplier_name": supplier["supplier_name"],
        "products": catalog,
        "count": len(catalog)
    }


# ==========================================
# TOOL 3: CREATE PURCHASE REQUEST
# ==========================================

def create_purchase_request(
    requested_by: str,
    sku: str,
    quantity: int,
    required_date: str,
) -> dict[str, Any]:

    """Create an OPEN purchase request."""

    try:
        qty = int(quantity)

    except (TypeError, ValueError):
        raise ValueError(
            "quantity must be a whole number."
        )

    if qty <= 0:
        raise ValueError(
            "quantity must be greater than zero."
        )

    try:
        required = date.fromisoformat(required_date)

    except (TypeError, ValueError):
        raise ValueError(
            "required_date must use YYYY-MM-DD format."
        )

    if required < date.today():
        raise ValueError(
            "required_date cannot be in the past."
        )

    employees = _read_csv("employees.csv")

    employee = next(
        (
            e for e in employees
            if e["employee_id"] == requested_by
        ),
        None
    )

    if not employee or not _as_bool(
        employee.get("active", "True")
    ):
        raise ValueError(
            "requested_by must be an existing active employee ID."
        )

    products = _read_csv("products.csv")

    product = next(
        (
            p for p in products
            if p["sku"] == sku
            and _as_bool(p.get("active", "True"))
        ),
        None
    )

    if not product:
        raise ValueError(
            f"Active product {sku} was not found."
        )

    rows = _read_csv("purchase_requests.csv")

    request_id = _next_id(
        rows,
        "purchase_request_id",
        "PR-"
    )

    record = {
        "purchase_request_id": request_id,
        "requested_by": requested_by,
        "sku": sku,
        "quantity": str(qty),
        "required_date": required.isoformat(),
        "status": "open",
        "created_at": date.today().isoformat(),
    }

    rows.append(record)

    _write_csv(
        "purchase_requests.csv",
        rows,
        list(record.keys())
    )

    _audit(
        "create_purchase_request",
        f"Created {request_id} for {sku} x {qty}",
        "success",
        requested_by
    )

    return {
        "success": True,
        "purchase_request": record,
        "message": (
            "Request created with OPEN status; "
            "approval is still required."
        )
    }