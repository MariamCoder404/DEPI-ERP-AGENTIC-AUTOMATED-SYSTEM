"""
M4.3b.1 — Document Review Contracts & Trusted Extraction Boundary
=================================================================
Defines Pydantic v2 contracts, editable/protected field sets aligned with
``ExtractedDocumentData``, fail-closed authorization boundaries reusing
``ContextBridge``, and the trusted internal extraction boundary for
``DocumentReviewService``.

Persistence (SQLite) and state-changing transitions are deferred to M4.3b.2.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from shared.hr_support.hr.core import CallerContext

import abdelrahman.milestone_1.tools.document_tools as _doc_tools_mod
from abdelrahman.milestone_1.schemas.m1_schemas import (
    ExtractDocumentInput,
    ExtractedDocumentData,
    ToolStandardResponse,
)
from abdelrahman.milestone_1.utils.auth_helpers import (
    lookup_employee_profile,
    resolve_identity_context,
)
from abdelrahman.milestone_3.context_bridge import (
    BridgeResolution,
    ContextBridge,
    TrustedAuthProvider,
)
from abdelrahman.milestone_4.sqlite_audit_sink import SQLiteAuditSink

if TYPE_CHECKING:
    from abdelrahman.milestone_4.document_review_repository import DocumentReviewRepository

ReviewStatus = Literal["pending_review", "corrected", "approved", "rejected"]
ReviewDecision = Literal["approved", "rejected"]
DocumentType = Literal["invoice", "purchase_order", "contract"]
ReviewAction = Literal["created", "corrected", "approved", "rejected"]

TERMINAL_REVIEW_STATUSES: frozenset[str] = frozenset({"approved", "rejected"})

ALLOWED_REVIEW_TRANSITIONS: dict[str, frozenset[str]] = {
    "pending_review": frozenset({"corrected", "approved", "rejected"}),
    "corrected": frozenset({"corrected", "approved", "rejected"}),
    "approved": frozenset(),
    "rejected": frozenset(),
}

# Aligned strictly with ExtractedDocumentData (m1_schemas.py)
EDITABLE_EXTRACTED_FIELDS: frozenset[str] = frozenset(
    {
        "invoice_number",
        "supplier_name",
        "po_reference",
        "contract_reference",
        "effective_date",
        "expiry_date",
        "total_amount",
        "currency",
        "line_items",
    }
)

PROTECTED_EXTRACTED_FIELDS: frozenset[str] = frozenset(
    {
        "expected_doc_type",
        "document_id",
        "storage_url",
        "confidence_score",
        "field_confidence",
        "field_provenance",
        "review_status",
        "auto_transaction_allowed",
    }
)

_STRING_EDITABLE_FIELDS: frozenset[str] = frozenset(
    {
        "invoice_number",
        "supplier_name",
        "po_reference",
        "contract_reference",
        "effective_date",
        "expiry_date",
        "currency",
    }
)

_DOC_TYPE_ALLOWED_DOMAINS: dict[str, frozenset[str]] = {
    "invoice": frozenset({"finance", "procurement"}),
    "purchase_order": frozenset({"procurement", "finance"}),
    # Aligned with record_matching_tools._RESTRICTED_DATASET_ALLOWED_ROLES["contracts"]
    "contract": frozenset({"procurement", "finance"}),
}


class ReviewError(Exception):
    """Base error for DocumentReviewService operations."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message


class ReviewAuthorizationError(ReviewError):
    """Raised when caller authentication or authorization fails closed."""


class ReviewExtractionError(ReviewError):
    """Raised when trusted internal extraction is unavailable or fails."""


class ReviewNotFoundError(ReviewError):
    """Raised when a target review record does not exist."""

    def __init__(self, review_id: str) -> None:
        super().__init__("REVIEW_NOT_FOUND", f"Review '{review_id}' was not found.")


class ReviewStateError(ReviewError):
    """Raised on illegal review state transitions."""

    def __init__(self, message: str) -> None:
        super().__init__("INVALID_TRANSITION", message)


class ReviewVersionConflictError(ReviewError):
    """Raised when expected_version does not match the persisted review version."""

    def __init__(self, review_id: str, expected_version: int) -> None:
        super().__init__(
            "REVIEW_VERSION_CONFLICT",
            f"Version conflict for review '{review_id}' (expected version {expected_version}).",
        )


class ReviewGateError(ReviewError):
    """Raised when the trusted invoice review gate fails closed."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(error_code, message)


def validate_corrections_against_schema(corrections: dict[str, Any]) -> dict[str, Any]:
    """
    Validate correction keys and values strictly against ``ExtractedDocumentData``.

    Rejects empty corrections, protected fields, unknown fields, and invalid
    field value types (including booleans for numeric fields).
    """
    if not isinstance(corrections, dict) or not corrections:
        raise ValueError("corrections must be a non-empty dictionary.")

    for key, val in corrections.items():
        if key in PROTECTED_EXTRACTED_FIELDS:
            raise ValueError(
                f"Protected field '{key}' cannot be modified via review corrections."
            )
        if key not in EDITABLE_EXTRACTED_FIELDS:
            raise ValueError(f"Unknown correction field '{key}'.")
        if key in _STRING_EDITABLE_FIELDS:
            if val is not None and not isinstance(val, str):
                raise ValueError(f"Field '{key}' must be a string or None.")
            if key == "currency" and (not isinstance(val, str) or not val.strip()):
                raise ValueError("Field 'currency' must be a non-empty string.")
        elif key == "total_amount":
            if val is not None and (isinstance(val, bool) or not isinstance(val, (int, float))):
                raise ValueError("Field 'total_amount' must be numeric (non-boolean) or None.")
        elif key == "line_items":
            if not isinstance(val, list) or any(not isinstance(item, dict) for item in val):
                raise ValueError("Field 'line_items' must be a list of dictionaries.")

    # Validate against the canonical Pydantic model
    ExtractedDocumentData.model_validate({"confidence_score": 1.0, **corrections})
    return dict(corrections)


# ---------------------------------------------------------------------------
# Caller-facing Input Contracts (extra='forbid', no auth/extracted_data fields)
# ---------------------------------------------------------------------------


class CreateReviewInput(BaseModel):
    """
    Caller-facing input to initiate a document review.

    Security: callers provide document identifiers and expected type only.
    ``extracted_data``, ``AuthContext``, ``reviewer_id``, and ``status`` are
    rejected via ``extra='forbid'``.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    document_id: str = Field(..., min_length=1, max_length=64)
    related_id: Optional[str] = Field(None, min_length=1, max_length=64)
    expected_doc_type: DocumentType
    correlation_id: Optional[str] = Field(None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def _validate_non_blank(self) -> "CreateReviewInput":
        if not self.document_id.strip():
            raise ValueError("document_id must not be blank.")
        if self.related_id is not None and not self.related_id.strip():
            raise ValueError("related_id must not be blank when provided.")
        return self


class CorrectReviewInput(BaseModel):
    """Caller-facing input to submit field corrections on a pending/corrected review."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    review_id: str = Field(..., min_length=1, max_length=64)
    expected_version: int = Field(..., ge=1)
    corrections: dict[str, Any] = Field(..., min_length=1)
    reason: str = Field(..., min_length=1, max_length=500)
    correlation_id: Optional[str] = Field(None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def _validate_corrections_and_reason(self) -> "CorrectReviewInput":
        if not self.review_id.strip():
            raise ValueError("review_id must not be blank.")
        if not self.reason.strip():
            raise ValueError("reason must not be blank.")
        self.corrections = validate_corrections_against_schema(self.corrections)
        return self


class ResolveReviewInput(BaseModel):
    """Caller-facing input to approve or reject a document review."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    review_id: str = Field(..., min_length=1, max_length=64)
    expected_version: int = Field(..., ge=1)
    decision: ReviewDecision
    reason: str = Field(..., min_length=1, max_length=500)
    correlation_id: Optional[str] = Field(None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def _validate_strings(self) -> "ResolveReviewInput":
        if not self.review_id.strip():
            raise ValueError("review_id must not be blank.")
        if not self.reason.strip():
            raise ValueError("reason must not be blank.")
        return self


class GetReviewInput(BaseModel):
    """Caller-facing input to fetch a single unique review by review_id or document_id."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    review_id: Optional[str] = Field(None, min_length=1, max_length=64)
    document_id: Optional[str] = Field(None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def _require_unambiguous_selector(self) -> "GetReviewInput":
        provided = sum(1 for v in (self.review_id, self.document_id) if v is not None)
        if provided != 1:
            raise ValueError(
                "Provide exactly one unique selector: review_id or document_id."
            )
        return self


class ListReviewsInput(BaseModel):
    """Caller-facing input to list document reviews (supports non-unique related_id)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    status: Optional[ReviewStatus] = None
    document_type: Optional[DocumentType] = None
    related_id: Optional[str] = Field(None, min_length=1, max_length=64)
    limit: int = Field(50, ge=1, le=200)


# ---------------------------------------------------------------------------
# Output / State Contracts
# ---------------------------------------------------------------------------


class DocumentReviewRecord(BaseModel):
    """
    Persistent state contract for a document review.

    Revision/version semantics:
      - Creation produces ``revision_count = 1`` and ``version = 1``.
      - Every successful subsequent state change increments ``version``.
      - Correction increments ``revision_count`` and ``version``.
      - Resolution increments ``version`` and records a revision.
    """

    model_config = ConfigDict(extra="forbid")

    review_id: str
    document_id: str
    related_id: Optional[str] = None
    document_type: DocumentType
    status: ReviewStatus
    original_extracted: dict[str, Any]
    effective_data: dict[str, Any]
    revision_count: int = Field(1, ge=1)
    version: int = Field(1, ge=1)
    reviewer_id: Optional[str] = None
    reviewer_verified: bool = False
    reason: Optional[str] = None
    approved_for_downstream: bool = False
    created_at: str
    updated_at: str


class ReviewRevision(BaseModel):
    """Immutable audit-grade revision entry for a document review."""

    model_config = ConfigDict(extra="forbid")

    revision_id: str
    review_id: str
    revision_number: int = Field(..., ge=1)
    action: ReviewAction
    actor_id: Optional[str] = None
    auth_verified: bool = False
    corrections: dict[str, Any] = Field(default_factory=dict)
    reason: str
    created_at: str


class ApprovedInvoiceReview(BaseModel):
    """Trusted, validated invoice payload and review metadata for reconciliation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    review_id: str
    document_id: str
    invoice_id: str
    version: int = Field(..., ge=1)
    reviewer_id: str
    effective_data: dict[str, Any]


# ---------------------------------------------------------------------------
# Service Boundary (M4.3b.1: Auth & Trusted Extraction Boundary Only)
# ---------------------------------------------------------------------------


class DocumentReviewService:
    """
    Document Review service boundary (M4.3b.1).

    Security invariants:
      - Never accepts caller-supplied ``extracted_data`` or ``AuthContext``.
      - Resolves caller identity exclusively via ``ContextBridge`` + ``TrustedAuthProvider``.
      - Fails closed when no ``TrustedAuthProvider`` or ``extractor`` is available.
      - Reuses ``employees.csv`` profile roles (``employee | manager | approver``)
        without inventing new privileged roles.
    """

    def __init__(
        self,
        *,
        auth_provider: Optional[TrustedAuthProvider] = None,
        audit_sink: Optional[SQLiteAuditSink] = None,
        repository: Optional["DocumentReviewRepository"] = None,
    ) -> None:
        """
        Initialize ``DocumentReviewService``.

        Limitation (M4.3b.2.2): enforces at most one review per ``document_id``
        (``DUPLICATE_REVIEW``). Reopening or multi-generation reviews are not
        supported in this milestone.

        Trust assumption: uses the server-side M1 ``extract_document_data``
        implementation directly; external callers cannot inject an extractor
        callable.
        """
        self._bridge = ContextBridge(auth_provider=auth_provider)
        self._audit_sink = audit_sink
        self._repository = repository
        if self._audit_sink is not None:
            if not isinstance(self._audit_sink, SQLiteAuditSink):
                from abdelrahman.milestone_4.document_review_repository import (
                    ReviewPersistenceError,
                )

                raise ReviewPersistenceError(
                    "AUDIT_SINK_UNAVAILABLE",
                    "DocumentReviewService requires a persistent SQLiteAuditSink.",
                )
            if self._repository is None:
                from abdelrahman.milestone_4.document_review_repository import (
                    DocumentReviewRepository,
                )

                self._repository = DocumentReviewRepository()
            self._repository.init_schema(self._audit_sink)

    def _require_persistence(self) -> tuple[SQLiteAuditSink, "DocumentReviewRepository"]:
        if self._audit_sink is None or self._repository is None:
            from abdelrahman.milestone_4.document_review_repository import (
                ReviewPersistenceError,
            )

            raise ReviewPersistenceError(
                "AUDIT_SINK_UNAVAILABLE",
                "Persistent SQLiteAuditSink is required for document review storage.",
            )
        return self._audit_sink, self._repository

    def authorize_operation(
        self,
        caller: CallerContext,
        operation: Literal["create", "read", "list", "correct", "resolve"],
        *,
        document_type: Optional[DocumentType] = None,
    ) -> tuple[BridgeResolution, dict[str, Any]]:
        """
        Fail-closed authorization using ``ContextBridge`` and ``employees.csv``.

        - Requires a configured ``TrustedAuthProvider`` returning ``verified=True``.
        - Verifies that the ``employees.csv`` profile belongs to the exact
          authenticated ``actor_id`` (never trusting ``CallerContext.role``).
        - ``correct``, ``resolve``, and ``list`` require an active
          ``employees.csv`` profile with role ``manager`` or ``approver``.
        - When ``document_type`` is provided, requires ``department_domain``
          to be authorized for that document type.
        """
        if not self._bridge.has_trusted_provider:
            raise ReviewAuthorizationError(
                "UNVERIFIED_CALLER",
                "Document review requires a configured TrustedAuthProvider.",
            )

        b_res = self._bridge.resolve(caller)
        if not b_res.allowed or not b_res.auth_verified or b_res.auth_context is None:
            raise ReviewAuthorizationError(
                b_res.error_code or "UNVERIFIED_CALLER",
                b_res.reason or "Caller identity could not be verified.",
            )

        auth_res = resolve_identity_context(
            b_res.tool_caller_roles,
            b_res.auth_context,
            allow_unverified_fallback=False,
        )
        if not auth_res.allowed or not auth_res.auth_verified or not auth_res.actor_id:
            raise ReviewAuthorizationError(
                auth_res.error_code or "UNVERIFIED_AUTH_CONTEXT",
                "Verified AuthContext with usable RBAC roles is required.",
            )

        profile = lookup_employee_profile(auth_res.actor_id)
        if profile is None or not profile["active"]:
            raise ReviewAuthorizationError(
                "INACTIVE_ACTOR",
                f"Employee '{auth_res.actor_id}' is missing or inactive in employees.csv.",
            )

        if profile["employee_id"].strip().upper() != auth_res.actor_id.strip().upper():
            raise ReviewAuthorizationError(
                "IDENTITY_MISMATCH",
                "Authenticated actor_id does not match employee profile.",
            )

        if operation in {"read", "list", "correct", "resolve"} and profile["role"] not in {"manager", "approver"}:
            raise ReviewAuthorizationError(
                "FORBIDDEN",
                f"Operation '{operation}' requires an active 'manager' or 'approver' profile in employees.csv.",
            )

        if document_type is not None:
            allowed_domains = _DOC_TYPE_ALLOWED_DOMAINS[document_type]
            if profile["department_domain"] not in allowed_domains:
                raise ReviewAuthorizationError(
                    "FORBIDDEN",
                    f"Department '{profile['department_domain']}' is not authorized for '{document_type}' reviews.",
                )

        return b_res, profile

    def authorize_record_read(
        self,
        caller: CallerContext,
        record: DocumentReviewRecord,
    ) -> tuple[BridgeResolution, dict[str, Any]]:
        """Fail-closed scope check before returning a ``DocumentReviewRecord``."""
        b_res, profile = self.authorize_operation(
            caller, "read", document_type=record.document_type
        )
        return b_res, profile

    def authorize_list_scope(
        self,
        caller: CallerContext,
        params: ListReviewsInput,
    ) -> tuple[BridgeResolution, dict[str, Any], tuple[DocumentType, ...]]:
        """
        Fail-closed scope check for listing reviews.

        Returns the subset of ``DocumentType`` values the caller's verified
        ``employees.csv`` department is authorized to list.
        """
        b_res, profile = self.authorize_operation(
            caller, "list", document_type=params.document_type
        )
        dept = profile["department_domain"]
        if params.document_type is not None:
            return b_res, profile, (params.document_type,)
        allowed_types = tuple(
            dt for dt, doms in _DOC_TYPE_ALLOWED_DOMAINS.items() if dept in doms
        )
        if not allowed_types:
            raise ReviewAuthorizationError(
                "FORBIDDEN",
                f"Department '{dept}' has no authorized document review scopes.",
            )
        return b_res, profile, allowed_types  # type: ignore[return-value]

    def run_trusted_extraction(
        self,
        params: CreateReviewInput,
        *,
        caller: CallerContext,
        file_name: Optional[str] = None,
    ) -> tuple[ExtractedDocumentData, ToolStandardResponse, BridgeResolution]:
        """
        Authenticate caller and invoke the internal trusted M1 extraction boundary.

        External callers cannot supply ``extracted_data`` or override the
        extractor callable.
        """
        b_res, _profile = self.authorize_operation(
            caller, "create", document_type=params.expected_doc_type
        )
        extractor_fn = getattr(_doc_tools_mod, "extract_document_data", None)
        if extractor_fn is None or not callable(extractor_fn):
            raise ReviewExtractionError(
                "EXTRACTOR_UNAVAILABLE",
                "Trusted document extraction backend is not configured.",
            )

        corr = params.correlation_id or caller.correlation_id
        extract_req = ExtractDocumentInput(
            file_name=file_name or f"{params.document_id}.txt",
            expected_doc_type=params.expected_doc_type,
            document_id=params.document_id,
            correlation_id=corr,
        )
        raw_resp = extractor_fn(extract_req)
        if not isinstance(raw_resp, ToolStandardResponse):
            raise ReviewExtractionError(
                "INVALID_EXTRACTION_RESPONSE",
                "Trusted extractor did not return a ToolStandardResponse.",
            )
        if raw_resp.status == "failed":
            raise ReviewExtractionError(
                raw_resp.error_code or "EXTRACTION_FAILED",
                raw_resp.summary,
            )

        try:
            extracted = ExtractedDocumentData.model_validate(raw_resp.data)
        except ValidationError as exc:
            raise ReviewExtractionError(
                "INVALID_EXTRACTED_DATA",
                f"Trusted extraction returned invalid ExtractedDocumentData: {exc}",
            ) from exc

        return extracted, raw_resp, b_res

    @staticmethod
    def build_initial_review_draft(
        params: CreateReviewInput,
        *,
        review_id: str,
        revision_id: str,
        extracted: ExtractedDocumentData,
        bridge_resolution: BridgeResolution,
        reason: str = "Initial review created from trusted extraction.",
    ) -> tuple[DocumentReviewRecord, ReviewRevision]:
        """
        Construct the initial ``DocumentReviewRecord`` and ``ReviewRevision`` (v1/rev1)
        from a trusted internal extraction result (no persistence in M4.3b.1).
        """
        now = datetime.now(timezone.utc).isoformat()
        original = extracted.model_dump(mode="json")
        record = DocumentReviewRecord(
            review_id=review_id,
            document_id=params.document_id,
            related_id=params.related_id,
            document_type=params.expected_doc_type,
            status="pending_review",
            original_extracted=original,
            effective_data=dict(original),
            revision_count=1,
            version=1,
            reviewer_id=None,
            reviewer_verified=False,
            reason=reason,
            approved_for_downstream=False,
            created_at=now,
            updated_at=now,
        )
        revision = ReviewRevision(
            revision_id=revision_id,
            review_id=review_id,
            revision_number=1,
            action="created",
            actor_id=bridge_resolution.actor_id,
            auth_verified=bridge_resolution.auth_verified,
            corrections={},
            reason=reason,
            created_at=now,
        )
        return record, revision

    # ------------------------------------------------------------------
    # Persistent Operations (M4.3b.2.2: Atomic Creation & Scoped Reads)
    # ------------------------------------------------------------------

    def create_review(
        self,
        params: CreateReviewInput,
        *,
        caller: CallerContext,
        file_name: Optional[str] = None,
    ) -> DocumentReviewRecord:
        """
        Authenticate caller, run trusted internal extraction, and atomically
        persist the review, initial revision (v1/rev1), and audit event using
        one ``SQLiteAuditSink.transaction()`` connection.
        """
        sink, repo = self._require_persistence()
        extracted, _raw_resp, b_res = self.run_trusted_extraction(
            params, caller=caller, file_name=file_name
        )

        review_id = f"REV-{uuid.uuid4().hex[:12]}"
        revision_id = f"REVN-{uuid.uuid4().hex[:12]}"
        record, revision = self.build_initial_review_draft(
            params,
            review_id=review_id,
            revision_id=revision_id,
            extracted=extracted,
            bridge_resolution=b_res,
        )
        corr = params.correlation_id or caller.correlation_id

        with sink.transaction() as conn:
            repo.insert_review_in_tx(conn, record)
            repo.insert_revision_in_tx(conn, revision)
            sink.log_event_in_tx(
                conn,
                correlation_id=corr,
                event_type="document_review_created",
                status=record.status,
                summary=f"Created document review '{record.review_id}' for '{record.document_id}'.",
                agent_name="document_review_service",
                tool_name="create_review",
                action="create",
                actor_id=b_res.actor_id,
                auth_verified=b_res.auth_verified,
                inputs={
                    "document_id": record.document_id,
                    "related_id": record.related_id,
                    "document_type": record.document_type,
                },
                outputs={
                    "review_id": record.review_id,
                    "status": record.status,
                    "version": record.version,
                    "revision_count": record.revision_count,
                },
                audit_metadata={
                    "review_id": record.review_id,
                    "document_id": record.document_id,
                    "related_id": record.related_id,
                    "document_type": record.document_type,
                    "revision_number": 1,
                    "version": 1,
                },
            )
        return record

    def get_review(
        self,
        params: GetReviewInput,
        *,
        caller: CallerContext,
    ) -> Optional[DocumentReviewRecord]:
        """
        Fetch a single unique review by ``review_id`` or ``document_id`` after
        verifying caller identity and record-level authorization scope.
        """
        sink, repo = self._require_persistence()
        self.authorize_operation(caller, "read")

        with sink.transaction() as conn:
            if params.review_id is not None:
                record = repo.get_by_review_id(conn, params.review_id)
            else:
                assert params.document_id is not None
                record = repo.get_by_document_id(conn, params.document_id)

        if record is None:
            return None
        self.authorize_record_read(caller, record)
        return record

    def list_reviews(
        self,
        params: ListReviewsInput,
        *,
        caller: CallerContext,
    ) -> list[DocumentReviewRecord]:
        """
        List reviews filtered by ``status``, ``document_type``, and ``related_id``
        strictly within the caller's authorized department scope.
        """
        sink, repo = self._require_persistence()
        _b_res, _profile, allowed_types = self.authorize_list_scope(caller, params)

        with sink.transaction() as conn:
            return repo.list_reviews(
                conn,
                allowed_document_types=allowed_types,
                status=params.status,
                related_id=params.related_id,
                limit=params.limit,
            )

    def get_history(
        self,
        review_id: str,
        *,
        caller: CallerContext,
    ) -> list[ReviewRevision]:
        """Return append-only revision history after verifying record read access."""
        sink, repo = self._require_persistence()
        record = self.get_review(GetReviewInput(review_id=review_id), caller=caller)
        if record is None:
            return []
        with sink.transaction() as conn:
            return repo.list_revisions(conn, record.review_id)

    def correct_review(
        self,
        params: CorrectReviewInput,
        *,
        caller: CallerContext,
    ) -> DocumentReviewRecord:
        """
        Apply validated field corrections to a ``pending_review`` or ``corrected``
        review atomically with optimistic concurrency control and audit logging.

        ``original_extracted`` is never modified, and ``reviewer_id`` remains
        unset until final resolution.
        """
        sink, repo = self._require_persistence()
        b_res, _profile = self.authorize_operation(caller, "correct")
        corr = params.correlation_id or caller.correlation_id

        with sink.transaction() as conn:
            current = repo.get_by_review_id(conn, params.review_id)
            if current is None:
                raise ReviewNotFoundError(params.review_id)

            self.authorize_operation(
                caller, "correct", document_type=current.document_type
            )

            if "corrected" not in ALLOWED_REVIEW_TRANSITIONS.get(current.status, frozenset()):
                raise ReviewStateError(
                    f"Cannot correct review '{current.review_id}' from terminal status '{current.status}'."
                )

            if current.version != params.expected_version:
                raise ReviewVersionConflictError(current.review_id, params.expected_version)

            now = datetime.now(timezone.utc).isoformat()
            new_effective = {**current.effective_data, **params.corrections}
            new_version = current.version + 1
            new_rev_count = current.revision_count + 1

            updated = current.model_copy(
                update={
                    "status": "corrected",
                    "effective_data": new_effective,
                    "revision_count": new_rev_count,
                    "version": new_version,
                    "reviewer_id": None,
                    "reviewer_verified": False,
                    "reason": params.reason,
                    "approved_for_downstream": False,
                    "updated_at": now,
                }
            )
            revision = ReviewRevision(
                revision_id=f"REVN-{uuid.uuid4().hex[:12]}",
                review_id=current.review_id,
                revision_number=new_rev_count,
                action="corrected",
                actor_id=b_res.actor_id,
                auth_verified=b_res.auth_verified,
                corrections=dict(params.corrections),
                reason=params.reason,
                created_at=now,
            )

            repo.update_review_in_tx(conn, updated, expected_version=current.version)
            repo.insert_revision_in_tx(conn, revision)
            sink.log_event_in_tx(
                conn,
                correlation_id=corr,
                event_type="document_review_corrected",
                status=updated.status,
                summary=f"Corrected document review '{updated.review_id}' (v{updated.version}).",
                agent_name="document_review_service",
                tool_name="correct_review",
                action="correct",
                actor_id=b_res.actor_id,
                auth_verified=b_res.auth_verified,
                inputs={
                    "review_id": current.review_id,
                    "expected_version": params.expected_version,
                    "corrected_fields": sorted(params.corrections.keys()),
                },
                outputs={
                    "review_id": updated.review_id,
                    "status": updated.status,
                    "version": updated.version,
                    "revision_count": updated.revision_count,
                },
                audit_metadata={
                    "review_id": updated.review_id,
                    "document_id": updated.document_id,
                    "related_id": updated.related_id,
                    "document_type": updated.document_type,
                    "action": "corrected",
                    "old_version": current.version,
                    "new_version": updated.version,
                    "old_status": current.status,
                    "new_status": updated.status,
                    "revision_number": new_rev_count,
                    "corrected_fields": sorted(params.corrections.keys()),
                },
            )
            return updated

    def resolve_review(
        self,
        params: ResolveReviewInput,
        *,
        caller: CallerContext,
    ) -> DocumentReviewRecord:
        """
        Resolve a ``pending_review`` or ``corrected`` review as ``approved`` or
        ``rejected`` atomically with optimistic concurrency control and audit logging.
        """
        sink, repo = self._require_persistence()
        b_res, _profile = self.authorize_operation(caller, "resolve")
        corr = params.correlation_id or caller.correlation_id

        with sink.transaction() as conn:
            current = repo.get_by_review_id(conn, params.review_id)
            if current is None:
                raise ReviewNotFoundError(params.review_id)

            self.authorize_operation(
                caller, "resolve", document_type=current.document_type
            )

            if params.decision not in ALLOWED_REVIEW_TRANSITIONS.get(current.status, frozenset()):
                raise ReviewStateError(
                    f"Cannot resolve review '{current.review_id}' to '{params.decision}' from status '{current.status}'."
                )

            if current.version != params.expected_version:
                raise ReviewVersionConflictError(current.review_id, params.expected_version)

            now = datetime.now(timezone.utc).isoformat()
            new_version = current.version + 1
            new_rev_count = current.revision_count + 1
            approved_flag = params.decision == "approved"

            updated = current.model_copy(
                update={
                    "status": params.decision,
                    "revision_count": new_rev_count,
                    "version": new_version,
                    "reviewer_id": b_res.actor_id,
                    "reviewer_verified": b_res.auth_verified,
                    "reason": params.reason,
                    "approved_for_downstream": approved_flag,
                    "updated_at": now,
                }
            )
            revision = ReviewRevision(
                revision_id=f"REVN-{uuid.uuid4().hex[:12]}",
                review_id=current.review_id,
                revision_number=new_rev_count,
                action=params.decision,
                actor_id=b_res.actor_id,
                auth_verified=b_res.auth_verified,
                corrections={},
                reason=params.reason,
                created_at=now,
            )

            repo.update_review_in_tx(conn, updated, expected_version=current.version)
            repo.insert_revision_in_tx(conn, revision)
            sink.log_event_in_tx(
                conn,
                correlation_id=corr,
                event_type=f"document_review_{params.decision}",
                status=updated.status,
                summary=f"Resolved document review '{updated.review_id}' as '{params.decision}'.",
                agent_name="document_review_service",
                tool_name="resolve_review",
                action=params.decision,
                actor_id=b_res.actor_id,
                auth_verified=b_res.auth_verified,
                inputs={
                    "review_id": current.review_id,
                    "expected_version": params.expected_version,
                    "decision": params.decision,
                },
                outputs={
                    "review_id": updated.review_id,
                    "status": updated.status,
                    "version": updated.version,
                    "revision_count": updated.revision_count,
                    "approved_for_downstream": updated.approved_for_downstream,
                },
                audit_metadata={
                    "review_id": updated.review_id,
                    "document_id": updated.document_id,
                    "related_id": updated.related_id,
                    "document_type": updated.document_type,
                    "action": params.decision,
                    "old_version": current.version,
                    "new_version": updated.version,
                    "old_status": current.status,
                    "new_status": updated.status,
                    "revision_number": new_rev_count,
                    "approved_for_downstream": approved_flag,
                },
            )
            return updated

    def get_approved_invoice_for_reconciliation(
        self,
        document_id: str,
        invoice_id: str,
        *,
        caller: CallerContext,
    ) -> ApprovedInvoiceReview:
        """
        Fail-closed review gate for downstream invoice reconciliation.

        Authenticates ``caller`` via ``TrustedAuthProvider`` and ``employees.csv``
        (never trusting ``CallerContext``), reads the persisted review in a single
        ``SQLiteAuditSink.transaction()`` snapshot by authoritative ``document_id``,
        validates all approval invariants and ``effective_data`` schema, and returns
        ``ApprovedInvoiceReview`` (never ``original_extracted``).
        """
        sink, repo = self._require_persistence()
        self.authorize_operation(caller, "read", document_type="invoice")

        if not isinstance(document_id, str) or not document_id.strip():
            raise ReviewGateError("INVALID_GATE_INPUT", "document_id must be a non-empty string.")
        if not isinstance(invoice_id, str) or not invoice_id.strip():
            raise ReviewGateError("INVALID_GATE_INPUT", "invoice_id must be a non-empty string.")

        doc_id = document_id.strip()
        inv_id = invoice_id.strip()

        with sink.transaction() as conn:
            record = repo.get_by_document_id(conn, doc_id)

        if record is None:
            raise ReviewGateError(
                "REVIEW_MISSING",
                f"No persisted review exists for document_id '{doc_id}'.",
            )

        if record.document_id != doc_id:
            raise ReviewGateError(
                "DOCUMENT_ID_MISMATCH",
                f"Persisted review '{record.review_id}' document_id '{record.document_id}' does not match '{doc_id}'.",
            )

        if record.document_type != "invoice":
            raise ReviewGateError(
                "NON_INVOICE_DOCUMENT",
                f"Document '{doc_id}' has document_type '{record.document_type}', expected 'invoice'.",
            )

        if not isinstance(record.effective_data, dict) or not record.effective_data:
            raise ReviewGateError(
                "INVALID_EFFECTIVE_DATA",
                f"Review '{record.review_id}' is missing effective_data.",
            )

        try:
            validated_data = ExtractedDocumentData.model_validate(record.effective_data)
        except ValidationError as exc:
            raise ReviewGateError(
                "INVALID_EFFECTIVE_DATA",
                f"Review '{record.review_id}' effective_data failed schema validation: {exc}",
            ) from exc

        if (
            validated_data.expected_doc_type is not None
            and validated_data.expected_doc_type != "invoice"
        ):
            raise ReviewGateError(
                "NON_INVOICE_DOCUMENT",
                f"Review '{record.review_id}' effective_data has expected_doc_type '{validated_data.expected_doc_type}', expected 'invoice'.",
            )

        related_matches = record.related_id == inv_id if record.related_id is not None else None
        inv_num_matches = (
            validated_data.invoice_number == inv_id
            if validated_data.invoice_number is not None
            else None
        )
        if related_matches is False or inv_num_matches is False or (
            related_matches is None and inv_num_matches is None
        ):
            raise ReviewGateError(
                "INVOICE_ASSOCIATION_MISMATCH",
                f"Review '{record.review_id}' for document '{doc_id}' is not associated with invoice_id '{inv_id}'.",
            )

        if record.status != "approved":
            raise ReviewGateError(
                "REVIEW_NOT_APPROVED",
                f"Review '{record.review_id}' has status '{record.status}', expected 'approved'.",
            )

        if record.approved_for_downstream is not True:
            raise ReviewGateError(
                "INCOMPLETE_APPROVAL_METADATA",
                f"Review '{record.review_id}' does not have approved_for_downstream=True.",
            )

        if (
            record.reviewer_verified is not True
            or not isinstance(record.reviewer_id, str)
            or not record.reviewer_id.strip()
        ):
            raise ReviewGateError(
                "INCOMPLETE_APPROVAL_METADATA",
                f"Review '{record.review_id}' is missing verified reviewer metadata.",
            )

        return ApprovedInvoiceReview(
            review_id=record.review_id,
            document_id=record.document_id,
            invoice_id=inv_id,
            version=record.version,
            reviewer_id=record.reviewer_id,
            effective_data=dict(record.effective_data),
        )
