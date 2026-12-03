"""
Milestone 1 — Pydantic v2 Schemas
==================================
Defines the canonical data models for tool I/O, trusted caller context
boundaries, audit logging, and the standard response envelope mandated by
SDD Section 6.3.

Owner: Abdelrahman Rizk
"""

from __future__ import annotations

import uuid
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


# ---------------------------------------------------------------------------
# Trusted Authentication Context Boundary
# ---------------------------------------------------------------------------


class AuthContext(BaseModel):
    """
    Integration boundary for authenticated caller identity.

    SECURITY BOUNDARY:
        Constructing this model in Python with ``verified=True`` is NOT an
        authentication mechanism by itself. In production, trusted FastAPI
        middleware / JWT verification / gateway code MUST validate the caller's
        credentials and instantiate ``AuthContext(..., verified=True)`` before
        invoking any tool. Callers and LLM agents MUST NOT be allowed to inject
        or forge ``AuthContext``. Tools reject ``verified=False`` and never allow
        unverified role lists to satisfy privileged approvals or restricted reads.
    """

    model_config = ConfigDict(strict=True)

    actor_id: Optional[str] = Field(
        None, description="Authenticated user / employee ID (e.g. 'EMP-005')."
    )
    roles: list[str] = Field(
        default_factory=list,
        description="Verified RBAC roles from the authentication provider.",
    )
    verified: bool = Field(
        False,
        description="True only when verified by a trusted upstream auth provider.",
    )
    auth_source: str = Field(
        "unverified_caller_supplied",
        description="Origin of the auth context, e.g. 'jwt_middleware' or 'unverified_caller_supplied'.",
    )


# ---------------------------------------------------------------------------
# Evidence & Constraint primitives
# ---------------------------------------------------------------------------


class CitationEvidence(BaseModel):
    """A single citable chunk of documentary evidence."""

    model_config = ConfigDict(strict=True)

    document_id: str = Field(..., description="Unique ID of the source document.")
    document_title: str = Field(..., description="Human-readable document title.")
    chunk_id: str = Field(..., description="ID of the specific text chunk.")
    page_number: Optional[int] = Field(
        None, ge=1, description="1-based page number, if applicable."
    )
    citation_text: str = Field(
        ..., description="Verbatim text extracted from the chunk."
    )
    relevance_score: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        allow_inf_nan=False,
        description="Semantic relevance score [0, 1].",
    )


class ConstraintEvaluation(BaseModel):
    """Result of evaluating a single governance / policy rule."""

    model_config = ConfigDict(strict=True)

    rule_id: str = Field(..., description="Machine-stable rule identifier.")
    rule_name: str = Field(..., description="Human-readable rule name.")
    passed: bool = Field(..., description="Whether the rule was satisfied.")
    details: str = Field(..., description="Explanation or violation detail.")
    required_role: Optional[str] = Field(
        None, description="Role required to override or satisfy this rule."
    )


# ---------------------------------------------------------------------------
# Standard Tool Response Envelope — SDD §6.3
# ---------------------------------------------------------------------------

StatusLiteral = Literal[
    "success",
    "pending_approval",
    "blocked",
    "needs_review",
    "clarification_required",
    "failed",
]


class ToolStandardResponse(BaseModel):
    """
    Canonical response envelope returned by every tool execution.
    Matches SDD Section 6.3 and includes structured validation/error fields.
    """

    model_config = ConfigDict(strict=False)

    status: StatusLiteral = Field(
        ..., description="Outcome status of the tool execution."
    )
    summary: str = Field(
        ..., description="Human-readable summary of the result."
    )
    data: dict[str, Any] = Field(
        default_factory=dict,
        description="Primary payload / typed output of the tool.",
    )
    validation_messages: list[str] = Field(
        default_factory=list,
        description="Validation warnings, missing fields, or diagnostic messages.",
    )
    evidence: list[CitationEvidence] = Field(
        default_factory=list,
        description="Documentary citations backing the result.",
    )
    constraints: list[ConstraintEvaluation] = Field(
        default_factory=list,
        description="Governance rules evaluated during execution.",
    )
    approval_required: bool = Field(
        False, description="True when a human approval gate is triggered."
    )
    error_code: Optional[str] = Field(
        None, description="Machine-readable error code when applicable."
    )
    correlation_id: str = Field(
        default_factory=lambda: str(uuid.uuid4()),
        description="Request-scoped trace identifier (UUID).",
    )


# ---------------------------------------------------------------------------
# Tool-specific Input schemas
# ---------------------------------------------------------------------------


class RetrievePolicyInput(BaseModel):
    """Input schema for ``retrieve_policy``."""

    model_config = ConfigDict(strict=True)

    query: str = Field(
        ..., min_length=1, description="Natural-language policy query."
    )
    domain: str = Field(
        ...,
        min_length=1,
        description="Policy domain, e.g. 'procurement', 'finance', 'hr', 'inventory', 'sales', 'governance'.",
    )
    caller_roles: list[str] = Field(
        ...,
        min_length=1,
        description=(
            "Caller-supplied RBAC roles (treated as unverified unless "
            "auth_context with verified=True is provided)."
        ),
    )
    auth_context: Optional[AuthContext] = Field(
        None,
        description="Optional verified authentication context from upstream middleware.",
    )
    top_k: int = Field(
        3, ge=1, le=20, description="Max number of chunks to return."
    )
    correlation_id: Optional[str] = Field(
        None, description="Optional caller-supplied correlation ID."
    )

    @model_validator(mode="after")
    def _validate_non_blank_strings(self) -> "RetrievePolicyInput":
        if not self.query.strip():
            raise ValueError("query must not be empty or whitespace-only.")
        if not self.domain.strip():
            raise ValueError("domain must not be empty or whitespace-only.")
        if any(not isinstance(r, str) or not r.strip() for r in self.caller_roles):
            raise ValueError("caller_roles must contain non-empty strings.")
        return self


class ValidatePolicyInput(BaseModel):
    """Input schema for ``validate_policy_compliance``."""

    model_config = ConfigDict(strict=False)

    action_payload: dict[str, Any] = Field(
        ...,
        description=(
            "Proposed action details — e.g. action_type, amount, currency, "
            "department_id, supplier_id, discount_percent, leave_type, days."
        ),
    )
    context_evidence: list[CitationEvidence] = Field(
        default_factory=list,
        description="Additional policy evidence chunks supplied by caller.",
    )
    spending_threshold_limit: float = Field(
        50_000.0,
        ge=0,
        allow_inf_nan=False,
        description=(
            "Optional stricter monetary threshold in EGP above which manager approval is needed. "
            "Cannot raise or weaken the official POL-001 50,000 EGP threshold."
        ),
    )
    currency: str = Field(
        "EGP",
        min_length=3,
        max_length=10,
        description="Default ISO 4217 currency code for the action (SmartERP dataset uses EGP).",
    )
    caller_roles: list[str] = Field(
        ...,
        min_length=1,
        description=(
            "Caller-supplied RBAC roles (treated as unverified unless "
            "auth_context with verified=True is provided)."
        ),
    )
    auth_context: Optional[AuthContext] = Field(
        None,
        description="Optional verified authentication context from upstream middleware.",
    )
    allow_what_if_simulation: bool = Field(
        False,
        description=(
            "When True and authoritative CSV identifiers are absent, evaluate "
            "caller-supplied hypothetical values in non-authoritative simulation mode "
            "without ever returning an authoritative 'allowed' compliance decision."
        ),
    )
    correlation_id: Optional[str] = Field(
        None, description="Optional caller-supplied correlation ID."
    )

    @model_validator(mode="after")
    def _validate_inputs(self) -> "ValidatePolicyInput":
        if any(not isinstance(r, str) or not r.strip() for r in self.caller_roles):
            raise ValueError("caller_roles must contain non-empty strings.")
        if not self.currency.strip():
            raise ValueError("currency must not be empty or whitespace-only.")
        return self


class ExtractDocumentInput(BaseModel):
    """Input schema for ``extract_document_data``."""

    model_config = ConfigDict(strict=True)

    file_name: str = Field(..., min_length=1, description="Original file name.")
    file_content_base64_or_text: str = Field(
        "",
        description="Base-64 encoded binary/text or raw UTF-8 text content.",
    )
    expected_doc_type: str = Field(
        ...,
        min_length=1,
        description="Expected document type: 'invoice', 'purchase_order', 'contract'.",
    )
    document_id: Optional[str] = Field(
        None,
        description="Optional document ID from documents.csv for metadata lookup.",
    )
    storage_url: Optional[str] = Field(
        None,
        description="Optional external storage URL (e.g. s3://...) when content is remote.",
    )
    correlation_id: Optional[str] = Field(
        None, description="Optional caller-supplied correlation ID."
    )

    @model_validator(mode="after")
    def _validate_content_or_reference(self) -> "ExtractDocumentInput":
        has_content = bool(self.file_content_base64_or_text.strip())
        has_ref = bool((self.document_id or "").strip()) or bool((self.storage_url or "").strip())
        if not has_content and not has_ref:
            raise ValueError(
                "Either non-empty file_content_base64_or_text or a document_id/storage_url reference is required."
            )
        return self


# ---------------------------------------------------------------------------
# Extracted Document Data (nested payload)
# ---------------------------------------------------------------------------


class ExtractedDocumentData(BaseModel):
    """Typed extraction result embedded in ``ToolStandardResponse.data``."""

    model_config = ConfigDict(strict=False)

    expected_doc_type: Optional[str] = Field(
        None, description="Requested document type."
    )
    document_id: Optional[str] = Field(
        None, description="Matched document ID in documents.csv if available."
    )
    storage_url: Optional[str] = Field(
        None, description="Storage URI reference if available."
    )
    invoice_number: Optional[str] = Field(
        None, description="Extracted invoice number."
    )
    supplier_name: Optional[str] = Field(
        None, description="Extracted supplier / vendor name."
    )
    po_reference: Optional[str] = Field(
        None, description="Linked purchase-order reference."
    )
    contract_reference: Optional[str] = Field(
        None, description="Extracted contract reference (for contract documents)."
    )
    effective_date: Optional[str] = Field(
        None, description="Extracted effective date if present."
    )
    expiry_date: Optional[str] = Field(
        None, description="Extracted expiry date if present."
    )
    total_amount: Optional[float] = Field(
        None, ge=0, allow_inf_nan=False, description="Total monetary amount."
    )
    currency: str = Field("EGP", description="ISO 4217 currency code (dataset default: EGP).")
    line_items: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Itemised line entries.",
    )
    confidence_score: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        allow_inf_nan=False,
        description="Overall extraction confidence [0, 1].",
    )
    field_confidence: dict[str, float] = Field(
        default_factory=dict,
        description="Per-field extraction confidence scores [0, 1].",
    )
    field_provenance: dict[str, str] = Field(
        default_factory=dict,
        description="Source provenance description for each extracted field.",
    )
    review_status: Literal["approved_for_downstream", "needs_review", "unsupported_binary"] = Field(
        "needs_review",
        description="Document review status.",
    )
    auto_transaction_allowed: bool = Field(
        False,
        description="False whenever extraction is low-confidence, incomplete, or needs review.",
    )
