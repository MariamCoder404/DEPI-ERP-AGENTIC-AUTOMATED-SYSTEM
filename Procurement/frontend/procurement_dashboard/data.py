"""Read-only data access and transformations for the Procurement dashboard."""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = PROJECT_ROOT / "dataset"
PROCUREMENT_DEPARTMENT_ID = "DPT-02"


def read_csv(filename: str) -> list[dict[str, str]]:
    path = DATA_DIR / filename
    if not path.is_file():
        raise FileNotFoundError(f"Missing dataset file: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        return [
            {str(k): (v or "").strip() for k, v in row.items() if k is not None}
            for row in csv.DictReader(handle)
        ]


def _number(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def purchase_order_table() -> list[dict[str, Any]]:
    headers = read_csv("purchase_orders.csv")
    lines = read_csv("purchase_order_lines.csv")
    suppliers = {r["supplier_id"]: r.get("supplier_name", r["supplier_id"])
                 for r in read_csv("suppliers.csv")}
    totals: dict[str, float] = {}
    line_counts: dict[str, int] = {}
    for line in lines:
        po_id = line.get("po_id", "")
        totals[po_id] = totals.get(po_id, 0.0) + _number(line.get("quantity")) * _number(line.get("unit_price"))
        line_counts[po_id] = line_counts.get(po_id, 0) + 1
    result = []
    for header in headers:
        result.append({
            "PO ID": header.get("po_id", ""),
            "Supplier": suppliers.get(header.get("supplier_id", ""), header.get("supplier_id", "")),
            "Status": (header.get("status", "unknown") or "unknown").replace("_", " ").title(),
            "Created": header.get("created_at", ""),
            "Lines": line_counts.get(header.get("po_id", ""), 0),
            "Total (EGP)": round(totals.get(header.get("po_id", ""), 0.0), 2),
        })
    return result


def procurement_budgets() -> list[dict[str, Any]]:
    departments = {r["department_id"]: r.get("department_name", "") for r in read_csv("departments.csv")}
    rows = [r for r in read_csv("budgets.csv") if r.get("department_id") == PROCUREMENT_DEPARTMENT_ID]
    return [{
        "Period": row.get("period", ""),
        "Budget (EGP)": _number(row.get("budget_limit")),
        "Committed (EGP)": _number(row.get("committed_amount")),
        "Remaining (EGP)": _number(row.get("remaining_amount")),
        "Department": departments.get(row.get("department_id", ""), "Procurement"),
    } for row in rows]


def purchase_request_summary() -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in read_csv("purchase_requests.csv"):
        status = (row.get("status") or "unknown").strip().lower()
        counts[status] = counts.get(status, 0) + 1
    return counts


def procurement_recommendations() -> dict[str, Any]:
    # Reuse the same deterministic planning logic as the Procurement Agent.
    from tools.milestone_2_tools import generate_purchase_plan
    return generate_purchase_plan()
