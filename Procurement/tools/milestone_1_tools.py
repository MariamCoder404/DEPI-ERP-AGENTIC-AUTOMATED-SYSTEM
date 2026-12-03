"""Milestone 1 procurement tools backed by the project's canonical CSV dataset."""

from __future__ import annotations

import csv
import os
import tempfile
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

# All tools read/write the single project-level dataset folder.
DATA_DIR = Path(os.getenv("SMARTERP_DATA_DIR", Path(__file__).resolve().parents[2] / "dataset"))


def _read_csv(filename: str) -> list[dict[str, str]]:
    path = DATA_DIR / filename
    if not path.is_file():
        available = sorted(p.name for p in DATA_DIR.glob("*.csv")) if DATA_DIR.exists() else []
        raise FileNotFoundError(
            f"Required dataset file '{filename}' was not found in '{DATA_DIR}'. "
            f"Available CSV files: {', '.join(available) or 'none'}. "
            "Make sure the complete dataset is extracted into the project's dataset folder."
        )

    with path.open("r", newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        if not reader.fieldnames:
            raise ValueError(f"Dataset file '{filename}' has no header row.")
        return [
            {str(k): (v or "").strip() for k, v in row.items() if k is not None}
            for row in reader
        ]


def _write_csv(
    filename: str,
    rows: list[dict[str, Any]],
    fieldnames: list[str] | None = None,
) -> None:
    """Write a CSV atomically so an interrupted write cannot truncate the dataset."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / filename

    if fieldnames is None:
        if path.exists():
            with path.open("r", newline="", encoding="utf-8-sig") as source:
                fieldnames = next(csv.reader(source), [])
        elif rows:
            fieldnames = list(rows[0].keys())
        else:
            raise ValueError(f"Cannot determine columns for empty dataset '{filename}'.")

    if not fieldnames:
        raise ValueError(f"Dataset '{filename}' requires column names.")

    fd, temp_name = tempfile.mkstemp(prefix=f".{path.stem}_", suffix=".tmp", dir=DATA_DIR)
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _next_id(rows: list[dict[str, str]], key: str, prefix: str, width: int = 3) -> str:
    numbers = []
    for row in rows:
        value = row.get(key, "")
        if value.startswith(prefix) and value[len(prefix):].isdigit():
            numbers.append(int(value[len(prefix):]))
    return f"{prefix}{max(numbers, default=0) + 1:0{width}d}"


def _as_bool(value: Any) -> bool:
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


def _score(value: Any, field: str, maximum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be a number between 0 and {maximum}.")
    if not 0 <= number <= maximum:
        raise ValueError(f"{field} must be between 0 and {maximum}.")
    return number


def _audit(tool: str, action: str, outcome: str, actor: str = "system") -> None:
    """Append an audit event while preserving the dataset's existing columns."""
    filename = "audit_events.csv"
    rows = _read_csv(filename)
    fields = [
        "event_id", "correlation_id", "actor", "agent",
        "tool", "action", "timestamp", "outcome"
    ]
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


def create_supplier(
    supplier_name: str,
    country: str,
    rating: float = 0,
    reliability_score: float = 0,
    quality_score: float = 0,
) -> dict[str, Any]:
    """Create a supplier. Rating is 0-5; reliability/quality scores are 0-1."""
    name = str(supplier_name).strip()
    country = str(country).strip()
    if not name or not country:
        raise ValueError("supplier_name and country are required.")

    rating_value = _score(rating, "rating", 5)
    reliability = _score(reliability_score, "reliability_score", 1)
    quality = _score(quality_score, "quality_score", 1)

    rows = _read_csv("suppliers.csv")
    if any(r.get("supplier_name", "").casefold() == name.casefold() for r in rows):
        raise ValueError(f"Supplier '{name}' already exists.")

    record = {
        "supplier_id": _next_id(rows, "supplier_id", "SUP-"),
        "supplier_name": name,
        "country": country,
        "rating": str(rating_value),
        "reliability_score": str(reliability),
        "quality_score": str(quality),
        "active": "True",
    }
    rows.append(record)
    _write_csv("suppliers.csv", rows)
    _audit("create_supplier", f"Created supplier {record['supplier_id']}", "success")
    return {"success": True, "supplier": record}


def get_supplier_products(supplier_id: str) -> dict[str, Any]:
    """Return all catalog entries for an active supplier."""
    supplier_id = str(supplier_id).strip()
    suppliers = _read_csv("suppliers.csv")
    supplier = next((s for s in suppliers if s.get("supplier_id") == supplier_id), None)
    if not supplier:
        raise ValueError(f"Supplier '{supplier_id}' was not found.")
    if not _as_bool(supplier.get("active", "True")):
        raise ValueError(f"Supplier '{supplier_id}' is inactive.")

    products = {p["sku"]: p for p in _read_csv("products.csv")}
    catalog = []
    for item in _read_csv("supplier_products.csv"):
        if item.get("supplier_id") != supplier_id:
            continue
        product = products.get(item.get("sku", ""), {})
        catalog.append({
            "sku": item.get("sku"),
            "product_name": product.get("product_name"),
            "category": product.get("category"),
            "unit": product.get("unit"),
            "unit_price": float(item["unit_price"]),
            "moq": int(item["moq"]),
            "lead_time_days": int(item["lead_time_days"]),
            "quality_score": float(item.get("quality_score") or 0),
            "available": _as_bool(item.get("available")),
            "product_active": _as_bool(product.get("active", "True")),
        })

    return {
        "success": True,
        "supplier_id": supplier_id,
        "supplier_name": supplier["supplier_name"],
        "products": catalog,
        "count": len(catalog),
    }


def search_products(query: str) -> dict[str, Any]:
    """Search active products by SKU, product name, or category; include supplier offers."""
    term = str(query).strip().casefold()
    if not term:
        raise ValueError("query cannot be empty.")

    products = _read_csv("products.csv")
    suppliers = {s["supplier_id"]: s for s in _read_csv("suppliers.csv")}
    offers_by_sku: dict[str, list[dict[str, Any]]] = {}

    for offer in _read_csv("supplier_products.csv"):
        supplier = suppliers.get(offer.get("supplier_id", ""))
        if not supplier or not _as_bool(supplier.get("active", "True")):
            continue
        offers_by_sku.setdefault(offer["sku"], []).append({
            "supplier_id": supplier["supplier_id"],
            "supplier_name": supplier["supplier_name"],
            "unit_price": float(offer["unit_price"]),
            "moq": int(offer["moq"]),
            "lead_time_days": int(offer["lead_time_days"]),
            "quality_score": float(offer.get("quality_score") or 0),
            "available": _as_bool(offer.get("available")),
        })

    matches = []
    for product in products:
        if not _as_bool(product.get("active", "True")):
            continue
        searchable = " ".join([
            product.get("sku", ""),
            product.get("product_name", ""),
            product.get("category", ""),
        ]).casefold()
        if term in searchable:
            matches.append({
                "sku": product["sku"],
                "product_name": product["product_name"],
                "category": product.get("category"),
                "unit": product.get("unit"),
                "offers": offers_by_sku.get(product["sku"], []),
                "available_supplier_count": sum(
                    1 for x in offers_by_sku.get(product["sku"], []) if x["available"]
                ),
            })

    return {"success": True, "query": query, "products": matches, "count": len(matches)}


def create_purchase_request(
    requested_by: str,
    sku: str,
    quantity: int,
    required_date: str,
) -> dict[str, Any]:
    """Create an OPEN purchase request for an active employee and product."""
    try:
        qty = int(quantity)
    except (TypeError, ValueError):
        raise ValueError("quantity must be a whole number.")
    if qty <= 0:
        raise ValueError("quantity must be greater than zero.")

    try:
        required = date.fromisoformat(str(required_date))
    except (TypeError, ValueError):
        raise ValueError("required_date must use YYYY-MM-DD format.")
    if required < date.today():
        raise ValueError("required_date cannot be in the past.")

    employees = _read_csv("employees.csv")
    employee = next((e for e in employees if e.get("employee_id") == requested_by), None)
    if not employee or not _as_bool(employee.get("active", "True")):
        raise ValueError("requested_by must be an existing active employee ID.")

    products = _read_csv("products.csv")
    product = next((
        p for p in products
        if p.get("sku") == sku and _as_bool(p.get("active", "True"))
    ), None)
    if not product:
        raise ValueError(f"Active product '{sku}' was not found.")

    rows = _read_csv("purchase_requests.csv")
    record = {
        "purchase_request_id": _next_id(rows, "purchase_request_id", "PR-"),
        "requested_by": requested_by,
        "sku": sku,
        "quantity": str(qty),
        "required_date": required.isoformat(),
        "status": "open",
        "created_at": date.today().isoformat(),
    }
    rows.append(record)
    _write_csv("purchase_requests.csv", rows)
    _audit(
        "create_purchase_request",
        f"Created {record['purchase_request_id']} for {sku} x {qty}",
        "success",
        requested_by,
    )
    return {
        "success": True,
        "purchase_request": record,
        "message": "Request created with OPEN status; approval is still required.",
    }
