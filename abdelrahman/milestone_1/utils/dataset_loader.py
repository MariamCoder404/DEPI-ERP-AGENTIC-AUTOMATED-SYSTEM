"""
Shared Dataset Access & Text Utilities
=======================================
Provides a read-only CSV repository boundary over the repository's ``dataset``
directory, with a legacy fixture fallback to ``SmartERP_Synthetic_Dataset``,
plus shared deterministic text normalization and tokenization helpers reused
across Milestone 1 and Milestone 2 tools.

In future milestones, ``CSVDatasetRepository`` can be swapped for a SQLAlchemy /
PostgreSQL implementation adhering to ``DatasetRepository`` without rewriting
tool logic.

Owner: Abdelrahman Rizk
"""

from __future__ import annotations

import csv
import functools
import math
import re
from pathlib import Path
from typing import Any, Optional, Protocol


_REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
_PROJECT_DATASET_DIR = _REPOSITORY_ROOT / "dataset"
_LEGACY_DATASET_DIR = _REPOSITORY_ROOT / "SmartERP_Synthetic_Dataset"
_DEFAULT_DATASET_DIR: Path = (
    _PROJECT_DATASET_DIR if _PROJECT_DATASET_DIR.is_dir() else _LEGACY_DATASET_DIR
)

AVAILABLE_DATASETS: dict[str, str] = {
    "approval_requests": "approval_requests.csv",
    "attendance": "attendance.csv",
    "audit_events": "audit_events.csv",
    "budgets": "budgets.csv",
    "contracts": "contracts.csv",
    "departments": "departments.csv",
    "documents": "documents.csv",
    "employees": "employees.csv",
    "expenses": "expenses.csv",
    "goods_receipts": "goods_receipts.csv",
    "inventory_balance": "inventory_balance.csv",
    "invoices": "invoices.csv",
    "leave_balances": "leave_balances.csv",
    "leave_requests": "leave_requests.csv",
    "payments": "payments.csv",
    "payroll": "payroll.csv",
    "performance_metrics": "performance_metrics.csv",
    "policies": "policies.csv",
    "products": "products.csv",
    "purchase_order_lines": "purchase_order_lines.csv",
    "purchase_orders": "purchase_orders.csv",
    "purchase_requests": "purchase_requests.csv",
    "quotations": "quotations.csv",
    "quotation_lines": "quotation_lines.csv",
    "reservations": "reservations.csv",
    "sales_history": "sales_history.csv",
    "sales_order_lines": "sales_order_lines.csv",
    "sales_orders": "sales_orders.csv",
    "supplier_products": "supplier_products.csv",
    "suppliers": "suppliers.csv",
    "warehouses": "warehouses.csv",
}

# Canonical source columns from the integrated project's CSV contract. Extra
# columns are allowed, but removing a required column must not silently turn
# records into partial dictionaries consumed by policy/reconciliation tools.
REQUIRED_DATASET_COLUMNS: dict[str, tuple[str, ...]] = {
    "approval_requests": ("approval_request_id", "action_type", "related_id", "requested_by", "status", "payload_version", "created_at"),
    "attendance": ("employee_id", "attendance_date", "check_in", "check_out", "status", "hours_worked"),
    "audit_events": ("event_id", "correlation_id", "actor", "agent", "tool", "action", "timestamp", "outcome"),
    "budgets": ("budget_id", "department_id", "period", "budget_limit", "committed_amount", "remaining_amount", "currency"),
    "contracts": ("contract_id", "supplier_id", "title", "clause", "effective_date", "expiry_date", "access_scope"),
    "departments": ("department_id", "department_name"),
    "documents": ("document_id", "document_type", "related_id", "storage_url", "status", "confidence", "needs_review"),
    "employees": ("employee_id", "full_name", "email", "department_id", "role", "hire_date", "active"),
    "expenses": ("expense_id", "department_id", "category", "amount", "currency", "expense_date", "status"),
    "goods_receipts": ("receipt_id", "po_id", "sku", "received_quantity", "received_date", "warehouse_id"),
    "inventory_balance": ("sku", "warehouse_id", "on_hand_quantity", "reserved_quantity", "reorder_point", "reorder_quantity"),
    "invoices": ("invoice_id", "supplier_id", "po_id", "invoice_amount", "currency", "status", "extracted_confidence"),
    "leave_balances": ("employee_id", "annual_leave_balance", "sick_leave_balance", "unpaid_leave_balance"),
    "leave_requests": ("leave_request_id", "employee_id", "leave_type", "start_date", "end_date", "days", "status", "approver_id"),
    "payments": ("payment_id", "invoice_id", "supplier_id", "amount", "currency", "payment_date", "status"),
    "payroll": ("employee_id", "pay_period", "base_salary", "allowances", "deductions", "net_pay", "status"),
    "performance_metrics": ("employee_id", "period", "tasks_completed", "on_time_rate", "quality_score", "performance_rating", "capacity_hours", "utilization_rate"),
    "policies": ("policy_id", "title", "content", "access_scope", "version"),
    "products": ("sku", "product_name", "category", "unit", "unit_cost", "selling_price", "active"),
    "purchase_order_lines": ("po_id", "line_number", "sku", "quantity", "unit_price"),
    "purchase_orders": ("po_id", "supplier_id", "status", "created_at", "approved_by", "idempotency_key"),
    "purchase_requests": ("purchase_request_id", "requested_by", "sku", "quantity", "required_date", "status", "created_at"),
    "quotation_lines": ("quotation_id", "line_number", "sku", "quantity", "unit_price", "warehouse_id"),
    "quotations": ("quotation_id", "customer_name", "created_by", "created_at", "status", "discount_percent"),
    "reservations": ("reservation_id", "reference", "sku", "warehouse_id", "quantity", "requested_by", "created_at"),
    "sales_history": ("date", "sku", "warehouse_id", "quantity_sold", "unit_price", "promotion"),
    "sales_order_lines": ("sales_order_id", "line_number", "sku", "quantity", "unit_price", "warehouse_id"),
    "sales_orders": ("sales_order_id", "quotation_id", "customer_name", "status", "created_at"),
    "supplier_products": ("supplier_id", "sku", "unit_price", "moq", "lead_time_days", "quality_score", "available"),
    "suppliers": ("supplier_id", "supplier_name", "country", "rating", "reliability_score", "quality_score", "active"),
    "warehouses": ("warehouse_id", "name", "location", "capacity_units"),
}


class DatasetLoadError(Exception):
    """Base class for dataset lookup, schema, and content failures."""


class DatasetNotFoundError(DatasetLoadError, KeyError):
    """Raised when a requested dataset name is unknown or file is missing."""


class DatasetSchemaError(DatasetLoadError):
    """Raised when a CSV is missing required columns or has invalid headers."""


class DatasetFormatError(DatasetLoadError):
    """Raised when CSV content is malformed or rows have inconsistent widths."""


class DatasetRepository(Protocol):
    """Adapter boundary for reading ERP entity records."""

    def get_records(self, dataset_name: str) -> list[dict[str, str]]:
        """Return rows for the named dataset."""
        ...

    def get_columns(self, dataset_name: str) -> list[str]:
        """Return column headers for the named dataset."""
        ...


@functools.lru_cache(maxsize=64)
def _read_csv_cached(csv_path_str: str) -> tuple[tuple[str, ...], tuple[dict[str, str], ...]]:
    path = Path(csv_path_str)
    if not path.is_file():
        raise DatasetNotFoundError(f"Dataset file not found: {path}")
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            columns = tuple(next(reader, ()))
            if not columns or any(not column.strip() for column in columns):
                raise DatasetSchemaError(f"Dataset CSV has no valid header: {path}")
            if len(set(columns)) != len(columns):
                raise DatasetSchemaError(f"Dataset CSV has duplicate header columns: {path}")

            rows_list: list[dict[str, str]] = []
            for line_number, values in enumerate(reader, start=2):
                if not values:  # Ignore wholly blank lines, not malformed records.
                    continue
                if len(values) != len(columns):
                    raise DatasetFormatError(
                        f"Dataset CSV row has {len(values)} fields; expected {len(columns)} "
                        f"at {path}:{line_number}."
                    )
                rows_list.append(dict(zip(columns, values)))
            rows = tuple(rows_list)
    except (csv.Error, UnicodeDecodeError) as exc:
        raise DatasetFormatError(f"Dataset CSV is malformed at {path}: {exc}") from exc
    return columns, rows


class CSVDatasetRepository:
    """Read-only repository backed by the project's CSV dataset directory."""

    def __init__(self, dataset_dir: Path | None = None) -> None:
        self._dataset_dir = dataset_dir or _DEFAULT_DATASET_DIR

    @property
    def dataset_dir(self) -> Path:
        return self._dataset_dir

    def resolve_path(self, dataset_name: str) -> Path:
        key = dataset_name.strip().lower()
        if key.endswith(".csv"):
            key = key[:-4]
        filename = AVAILABLE_DATASETS.get(key)
        if not filename:
            raise DatasetNotFoundError(
                f"Unknown dataset '{dataset_name}'. Available datasets: {', '.join(sorted(AVAILABLE_DATASETS))}."
            )
        path = self._dataset_dir / filename
        if not path.is_file():
            raise DatasetNotFoundError(f"Dataset file missing on disk: {path}")
        return path

    def get_columns(self, dataset_name: str) -> list[str]:
        path = self.resolve_path(dataset_name)
        columns, _ = _read_csv_cached(str(path))
        self._validate_required_columns(dataset_name, columns, path)
        return list(columns)

    def get_records(self, dataset_name: str) -> list[dict[str, str]]:
        path = self.resolve_path(dataset_name)
        columns, rows = _read_csv_cached(str(path))
        self._validate_required_columns(dataset_name, columns, path)
        return [dict(row) for row in rows]

    @staticmethod
    def _validate_required_columns(dataset_name: str, columns: tuple[str, ...], path: Path) -> None:
        key = dataset_name.strip().lower()
        if key.endswith(".csv"):
            key = key[:-4]
        required = REQUIRED_DATASET_COLUMNS[key]
        missing = [column for column in required if column not in columns]
        if missing:
            raise DatasetSchemaError(
                f"Dataset CSV is missing required columns {missing}: {path}"
            )


_default_repo = CSVDatasetRepository()


def get_dataset_repository() -> CSVDatasetRepository:
    """Return the default read-only CSV repository instance."""
    return _default_repo


def load_dataset_records(dataset_name: str) -> list[dict[str, str]]:
    """Convenience helper returning shallow-copied rows from the CSV dataset."""
    return _default_repo.get_records(dataset_name)


def get_dataset_columns(dataset_name: str) -> list[str]:
    """Convenience helper returning column headers for the named dataset."""
    return _default_repo.get_columns(dataset_name)


def normalize_text(value: Any) -> str:
    """
    Normalize a scalar value for deterministic matching:
    converts to string, trims, collapses internal whitespace, and lowercases.
    """
    if value is None:
        return ""
    text = str(value).strip().lower()
    return re.sub(r"\s+", " ", text)


def tokenize_text(value: Any) -> set[str]:
    """Extract lowercase alphanumeric tokens from arbitrary text."""
    normalized = normalize_text(value)
    if not normalized:
        return set()
    return set(re.findall(r"[a-z0-9]+", normalized))


def parse_finite_float(
    value: Any,
    *,
    field_name: str,
    min_value: Optional[float] = None,
    max_value: Optional[float] = None,
    allow_zero: bool = True,
) -> tuple[Optional[float], Optional[str]]:
    """Parse a finite numeric value with explicit type, finiteness, and bounds checks."""
    if isinstance(value, bool) or value is None:
        return None, f"Invalid '{field_name}': expected a finite number, got {value!r}."
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None, f"Invalid '{field_name}': expected a finite number, got {value!r}."
    if not math.isfinite(parsed):
        return None, f"Invalid '{field_name}': value must be finite (not NaN or Inf)."
    if min_value is not None:
        if allow_zero and parsed < min_value:
            return None, f"Invalid '{field_name}': value {parsed} must be >= {min_value}."
        if not allow_zero and parsed <= min_value:
            return None, f"Invalid '{field_name}': value {parsed} must be > {min_value}."
    if max_value is not None and parsed > max_value:
        return None, f"Invalid '{field_name}': value {parsed} must be <= {max_value}."
    return parsed, None
