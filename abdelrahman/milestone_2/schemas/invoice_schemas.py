"""
Milestone 2 — Invoice Reconciliation Schemas
============================================
Defines Pydantic v2 input/output models for ``reconcile_supplier_invoice``.

Owner: Abdelrahman Rizk
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from abdelrahman.milestone_1.schemas.m1_schemas import AuthContext


class InvoiceLineInput(BaseModel):
    """Optional itemized invoice line supplied in ``InvoiceOverrideInput``."""

    model_config = ConfigDict(strict=True)

    sku: str = Field(..., min_length=1, description="Product SKU (e.g. 'SKU-001').")
    quantity: int = Field(..., ge=0, description="Invoiced quantity.")
    unit_price: float = Field(
        ..., ge=0.0, allow_inf_nan=False, description="Invoiced unit price."
    )

    @model_validator(mode="after")
    def _validate_line(self) -> "InvoiceLineInput":
        if not self.sku.strip():
            raise ValueError("sku must not be empty or whitespace-only.")
        return self


class InvoiceOverrideInput(BaseModel):
    """
    Optional structured invoice payload (e.g. output from document extraction)
    to reconcile against purchase orders and goods receipts without mutating CSVs.
    """

    model_config = ConfigDict(strict=False)

    po_id: Optional[str] = Field(None, description="Referenced purchase order ID.")
    supplier_id: Optional[str] = Field(None, description="Supplier ID on invoice.")
    invoice_amount: float = Field(
        ..., ge=0.0, allow_inf_nan=False, description="Invoice monetary total."
    )
    currency: str = Field("EGP", min_length=3, max_length=10, description="Invoice currency.")
    status: str = Field("extracted", description="Source invoice status.")
    extracted_confidence: Optional[float] = Field(
        None,
        ge=0.0,
        le=1.0,
        allow_inf_nan=False,
        description="Optional extraction confidence.",
    )
    needs_review: Optional[bool] = Field(
        None,
        description="Optional explicit review flag carried from upstream extraction.",
    )
    line_items: list[InvoiceLineInput] = Field(
        default_factory=list,
        description="Optional invoice line items for line-by-line verification.",
    )

    @model_validator(mode="before")
    @classmethod
    def _reject_booleans_for_numbers(cls, data: Any) -> Any:
        if isinstance(data, dict):
            for key in ("invoice_amount", "extracted_confidence"):
                if isinstance(data.get(key), bool):
                    raise ValueError(f"{key} must be numeric, not boolean.")
        return data

    @model_validator(mode="after")
    def _validate_override(self) -> "InvoiceOverrideInput":
        if not self.currency.strip():
            raise ValueError("currency must not be empty or whitespace-only.")
        if not self.status.strip():
            raise ValueError("status must not be empty or whitespace-only.")
        return self


class ReconcileInvoiceInput(BaseModel):
    """Input schema for ``reconcile_supplier_invoice``."""

    model_config = ConfigDict(strict=True)

    invoice_id: str = Field(
        ..., min_length=1, description="Invoice ID to reconcile (e.g. 'INV-003')."
    )
    caller_roles: list[str] = Field(
        ...,
        min_length=1,
        description="Caller-supplied RBAC roles (unverified unless auth_context is verified).",
    )
    auth_context: Optional[AuthContext] = Field(
        None,
        description="Optional verified authentication context from upstream middleware.",
    )
    invoice_data: Optional[InvoiceOverrideInput] = Field(
        None,
        description="Optional structured invoice payload to reconcile instead of reading invoices.csv.",
    )
    amount_tolerance: float = Field(
        0.0,
        ge=0.0,
        allow_inf_nan=False,
        description=(
            "Explicit numeric rounding tolerance in currency units. Defaults to 0.0 "
            "because SmartERP policies.csv defines no automatic variance tolerance; "
            "non-zero tolerances require verified Finance Manager/CFO AuthContext."
        ),
    )
    correlation_id: Optional[str] = Field(
        None, description="Optional caller-supplied correlation ID."
    )

    @model_validator(mode="after")
    def _validate_inputs(self) -> "ReconcileInvoiceInput":
        if not self.invoice_id.strip():
            raise ValueError("invoice_id must not be empty or whitespace-only.")
        if any(not isinstance(r, str) or not r.strip() for r in self.caller_roles):
            raise ValueError("caller_roles must contain non-empty strings.")
        return self


class LineVariance(BaseModel):
    """3-way line-level comparison across PO line, goods receipt, and invoice."""

    sku: str
    product_name: Optional[str] = None
    line_number: Optional[int] = None
    po_quantity: int
    po_unit_price: float
    po_line_total: float
    received_quantity: int = 0
    receipt_ids: list[str] = Field(default_factory=list)
    receipt_found: bool = False
    quantity_variance: int = 0  # received_quantity - po_quantity
    invoiced_quantity: Optional[int] = None
    invoiced_unit_price: Optional[float] = None
    unit_price_variance: Optional[float] = None
    invoice_quantity_variance: Optional[int] = None
    line_amount_variance: Optional[float] = None
    duplicate_receipt_ids: list[str] = Field(default_factory=list)
    unexpected_invoice_line: bool = False


class ReconciliationResult(BaseModel):
    """Typed output payload embedded in ``ToolStandardResponse.data``."""

    invoice_id: str
    po_id: Optional[str] = None
    supplier_id: Optional[str] = None
    po_supplier_id: Optional[str] = None
    supplier_name: Optional[str] = None
    supplier_active: Optional[bool] = None
    supplier_mismatch: bool = False
    invoice_amount: float
    po_total: Optional[float] = None
    received_value: Optional[float] = None
    amount_variance: Optional[float] = None  # invoice_amount - po_total
    currency: str = "EGP"
    expected_currency: str = "EGP"
    currency_mismatch: bool = False
    invoice_status: str
    po_status: Optional[str] = None
    po_approved_by: Optional[str] = None
    po_approval_verified: Optional[bool] = None
    document_id: Optional[str] = None
    document_needs_review: Optional[bool] = None
    extracted_confidence: Optional[float] = None
    confidence_threshold_used: float = 0.80
    low_confidence_extraction: bool = False
    payment_status: Optional[str] = None
    paid_amount: float = 0.0
    pending_payment_amount: float = 0.0
    payment_ids: list[str] = Field(default_factory=list)
    duplicate_payments: list[str] = Field(default_factory=list)
    duplicate_invoices: list[str] = Field(default_factory=list)
    duplicate_receipts: list[str] = Field(default_factory=list)
    duplicate_invoice_lines: list[str] = Field(default_factory=list)
    unexpected_invoice_skus: list[str] = Field(default_factory=list)
    unit_price_variances: list[str] = Field(default_factory=list)
    duplicate_request_detected: bool = False
    matched_identifiers: dict[str, Any] = Field(default_factory=dict)
    matched_fields: list[str] = Field(default_factory=list)
    missing_records: list[str] = Field(default_factory=list)
    missing_goods_receipts: list[str] = Field(default_factory=list)
    unexpected_receipts: list[str] = Field(default_factory=list)
    line_variances: list[LineVariance] = Field(default_factory=list)
    review_status: Literal["pass", "needs_review", "blocked", "failed"] = "pass"
    review_reasons: list[str] = Field(default_factory=list)
    auth_verified: bool = False
    auth_state: str = "missing_auth_context"
    approved_review_id: Optional[str] = None
    approved_review_version: Optional[int] = None
    approved_reviewer_id: Optional[str] = None
