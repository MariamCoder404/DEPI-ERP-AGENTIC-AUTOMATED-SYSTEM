"""
Shared Dataset Access & Text Utilities
=======================================
Provides a read-only CSV repository boundary over ``SmartERP_Synthetic_Dataset``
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


_DEFAULT_DATASET_DIR: Path = (
    Path(__file__).resolve().parents[3] / "SmartERP_Synthetic_Dataset"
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
    "sales_history": "sales_history.csv",
    "sales_order_lines": "sales_order_lines.csv",
    "sales_orders": "sales_orders.csv",
    "supplier_products": "supplier_products.csv",
    "suppliers": "suppliers.csv",
    "warehouses": "warehouses.csv",
}


class DatasetNotFoundError(KeyError):
    """Raised when a requested dataset name is unknown or file is missing."""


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
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        columns = tuple(reader.fieldnames or ())
        rows = tuple(dict(row) for row in reader)
    return columns, rows


class CSVDatasetRepository:
    """Read-only repository backed by CSV files in SmartERP_Synthetic_Dataset."""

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
        return list(columns)

    def get_records(self, dataset_name: str) -> list[dict[str, str]]:
        path = self.resolve_path(dataset_name)
        _, rows = _read_csv_cached(str(path))
        return [dict(row) for row in rows]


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
