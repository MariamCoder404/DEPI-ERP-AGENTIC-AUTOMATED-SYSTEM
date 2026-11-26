"""
Milestone 4.1 — Persistent SQLite Audit Trace
=============================================
Provides ``SQLiteAuditSink`` implementing ``AuditSink`` for durable,
queryable, thread-safe audit logging across application restarts.
"""

from abdelrahman.milestone_4.document_review import (
    ALLOWED_REVIEW_TRANSITIONS,
    EDITABLE_EXTRACTED_FIELDS,
    PROTECTED_EXTRACTED_FIELDS,
    CorrectReviewInput,
    CreateReviewInput,
    DocumentReviewRecord,
    DocumentReviewService,
    GetReviewInput,
    ListReviewsInput,
    ResolveReviewInput,
    ReviewAuthorizationError,
    ReviewError,
    ReviewExtractionError,
    ReviewNotFoundError,
    ReviewRevision,
    ReviewStateError,
    ReviewVersionConflictError,
    validate_corrections_against_schema,
)
from abdelrahman.milestone_4.document_review_repository import (
    DocumentReviewRepository,
    DuplicateReviewError,
    ReviewPersistenceError,
)
from abdelrahman.milestone_4.rag_citations import (
    RagChunkMetadata,
    RagQueryInput,
    RagQueryOutput,
    RagRetrievalService,
)
from abdelrahman.milestone_4.sqlite_audit_sink import (
    AuditPersistenceError,
    AuditTraceEvent,
    SQLiteAuditSink,
)

__all__ = [
    "ALLOWED_REVIEW_TRANSITIONS",
    "AuditPersistenceError",
    "AuditTraceEvent",
    "CorrectReviewInput",
    "CreateReviewInput",
    "DocumentReviewRecord",
    "DocumentReviewRepository",
    "DocumentReviewService",
    "DuplicateReviewError",
    "EDITABLE_EXTRACTED_FIELDS",
    "GetReviewInput",
    "ListReviewsInput",
    "PROTECTED_EXTRACTED_FIELDS",
    "RagChunkMetadata",
    "RagQueryInput",
    "RagQueryOutput",
    "RagRetrievalService",
    "ResolveReviewInput",
    "ReviewAuthorizationError",
    "ReviewError",
    "ReviewExtractionError",
    "ReviewNotFoundError",
    "ReviewPersistenceError",
    "ReviewRevision",
    "ReviewStateError",
    "ReviewVersionConflictError",
    "SQLiteAuditSink",
    "validate_corrections_against_schema",
]
