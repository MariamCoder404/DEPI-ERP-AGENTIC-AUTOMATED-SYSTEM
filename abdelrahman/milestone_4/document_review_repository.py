"""
M4.3b.2.2 — Document Review SQLite Repository
=============================================
Persistence-only SQLite repository for ``document_reviews`` and
``document_review_revisions``.

Responsibilities:
  - Idempotent schema initialization (tables, indexes, immutability triggers).
  - Parameterized SQL writes participating in an active ``SQLiteAuditSink`` transaction.
  - Parameterized reads and JSON deserialization into ``DocumentReviewRecord`` /
    ``ReviewRevision`` with explicit corrupt-data handling.
  - Authorization-agnostic: all RBAC/scope decisions stay in ``DocumentReviewService``.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Optional

from pydantic import ValidationError

from abdelrahman.milestone_4.document_review import (
    DocumentReviewRecord,
    DocumentType,
    ReviewError,
    ReviewRevision,
    ReviewStatus,
    ReviewVersionConflictError,
)
from abdelrahman.milestone_4.sqlite_audit_sink import SQLiteAuditSink


class ReviewPersistenceError(ReviewError):
    """Raised on SQLite persistence, transaction, or corrupt-data failures."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(error_code, message)


class DuplicateReviewError(ReviewError):
    """Raised when attempting to create a second review for the same document_id."""

    def __init__(self, document_id: str) -> None:
        super().__init__(
            "DUPLICATE_REVIEW",
            f"A review already exists for document_id '{document_id}'.",
        )


def _require_active_tx(conn: sqlite3.Connection) -> None:
    if not isinstance(conn, sqlite3.Connection):
        raise ReviewPersistenceError(
            "REVIEW_PERSISTENCE_ERROR",
            "Repository write requires a sqlite3.Connection.",
        )
    try:
        in_tx = conn.in_transaction
    except sqlite3.Error as exc:
        raise ReviewPersistenceError(
            "REVIEW_PERSISTENCE_ERROR",
            f"Supplied SQLite connection is closed or invalid: {exc}",
        ) from exc
    if not in_tx:
        raise ReviewPersistenceError(
            "REVIEW_PERSISTENCE_ERROR",
            "Repository write requires an active transaction.",
        )


def _deserialize_review(row: sqlite3.Row) -> DocumentReviewRecord:
    try:
        original = json.loads(row["original_extracted_json"])
        effective = json.loads(row["effective_data_json"])
        if not isinstance(original, dict) or not isinstance(effective, dict):
            raise ValueError("Extracted JSON payloads must deserialize to objects.")
        return DocumentReviewRecord(
            review_id=row["review_id"],
            document_id=row["document_id"],
            related_id=row["related_id"],
            document_type=row["document_type"],
            status=row["status"],
            original_extracted=original,
            effective_data=effective,
            revision_count=int(row["revision_count"]),
            version=int(row["version"]),
            reviewer_id=row["reviewer_id"],
            reviewer_verified=bool(row["reviewer_verified"]),
            reason=row["reason"],
            approved_for_downstream=bool(row["approved_for_downstream"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
    except (json.JSONDecodeError, TypeError, ValueError, ValidationError) as exc:
        raise ReviewPersistenceError(
            "CORRUPT_REVIEW_DATA",
            f"Failed to deserialize persisted review '{row['review_id']}': {exc}",
        ) from exc


def _deserialize_revision(row: sqlite3.Row) -> ReviewRevision:
    try:
        corrections = json.loads(row["corrections_json"])
        if not isinstance(corrections, dict):
            raise ValueError("corrections_json must deserialize to an object.")
        return ReviewRevision(
            revision_id=row["revision_id"],
            review_id=row["review_id"],
            revision_number=int(row["revision_number"]),
            action=row["action"],
            actor_id=row["actor_id"],
            auth_verified=bool(row["auth_verified"]),
            corrections=corrections,
            reason=row["reason"],
            created_at=row["created_at"],
        )
    except (json.JSONDecodeError, TypeError, ValueError, ValidationError) as exc:
        raise ReviewPersistenceError(
            "CORRUPT_REVIEW_DATA",
            f"Failed to deserialize persisted revision '{row['revision_id']}': {exc}",
        ) from exc


class DocumentReviewRepository:
    """Authorization-agnostic SQLite repository for document reviews and revisions."""

    def init_schema(self, audit_sink: SQLiteAuditSink) -> None:
        """
        Idempotently create ``document_reviews``, ``document_review_revisions``,
        indexes, and append-only / immutability triggers in the audit SQLite DB.
        """
        with audit_sink.transaction() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS document_reviews (
                    review_id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL UNIQUE,
                    related_id TEXT,
                    document_type TEXT NOT NULL
                        CHECK(document_type IN ('invoice', 'purchase_order', 'contract')),
                    status TEXT NOT NULL
                        CHECK(status IN ('pending_review', 'corrected', 'approved', 'rejected')),
                    original_extracted_json TEXT NOT NULL,
                    effective_data_json TEXT NOT NULL,
                    revision_count INTEGER NOT NULL CHECK(revision_count >= 1),
                    version INTEGER NOT NULL CHECK(version >= 1),
                    reviewer_id TEXT,
                    reviewer_verified INTEGER NOT NULL DEFAULT 0 CHECK(reviewer_verified IN (0, 1)),
                    reason TEXT,
                    approved_for_downstream INTEGER NOT NULL DEFAULT 0 CHECK(approved_for_downstream IN (0, 1)),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS document_review_revisions (
                    revision_id TEXT PRIMARY KEY,
                    review_id TEXT NOT NULL
                        REFERENCES document_reviews(review_id) ON DELETE RESTRICT,
                    revision_number INTEGER NOT NULL CHECK(revision_number >= 1),
                    action TEXT NOT NULL
                        CHECK(action IN ('created', 'corrected', 'approved', 'rejected')),
                    actor_id TEXT,
                    auth_verified INTEGER NOT NULL DEFAULT 0 CHECK(auth_verified IN (0, 1)),
                    corrections_json TEXT NOT NULL DEFAULT '{}',
                    reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE(review_id, revision_number)
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_doc_reviews_related_id ON document_reviews(related_id);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_doc_reviews_status ON document_reviews(status);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_doc_reviews_doc_type ON document_reviews(document_type);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_doc_revisions_review_id "
                "ON document_review_revisions(review_id, revision_number);"
            )
            # Immutability & append-only triggers
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_doc_reviews_immutable_original
                BEFORE UPDATE OF original_extracted_json ON document_reviews
                BEGIN
                    SELECT RAISE(ABORT, 'original_extracted_json is immutable');
                END;
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_doc_revisions_no_update
                BEFORE UPDATE ON document_review_revisions
                BEGIN
                    SELECT RAISE(ABORT, 'document_review_revisions is append-only');
                END;
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS trg_doc_revisions_no_delete
                BEFORE DELETE ON document_review_revisions
                BEGIN
                    SELECT RAISE(ABORT, 'document_review_revisions is append-only');
                END;
                """
            )

    def insert_review_in_tx(
        self, conn: sqlite3.Connection, record: DocumentReviewRecord
    ) -> None:
        """Insert a new ``DocumentReviewRecord`` inside the caller's active transaction."""
        _require_active_tx(conn)
        try:
            conn.execute(
                """
                INSERT INTO document_reviews (
                    review_id, document_id, related_id, document_type, status,
                    original_extracted_json, effective_data_json,
                    revision_count, version, reviewer_id, reviewer_verified,
                    reason, approved_for_downstream, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.review_id,
                    record.document_id,
                    record.related_id,
                    record.document_type,
                    record.status,
                    json.dumps(record.original_extracted, sort_keys=True),
                    json.dumps(record.effective_data, sort_keys=True),
                    record.revision_count,
                    record.version,
                    record.reviewer_id,
                    1 if record.reviewer_verified else 0,
                    record.reason,
                    1 if record.approved_for_downstream else 0,
                    record.created_at,
                    record.updated_at,
                ),
            )
        except sqlite3.IntegrityError as exc:
            msg = str(exc)
            if "document_id" in msg or "UNIQUE constraint failed" in msg:
                raise DuplicateReviewError(record.document_id) from exc
            raise ReviewPersistenceError(
                "REVIEW_PERSISTENCE_ERROR", f"Integrity error inserting review: {exc}"
            ) from exc
        except sqlite3.Error as exc:
            raise ReviewPersistenceError(
                "REVIEW_PERSISTENCE_ERROR", f"Failed to insert review: {exc}"
            ) from exc

    def update_review_in_tx(
        self,
        conn: sqlite3.Connection,
        record: DocumentReviewRecord,
        *,
        expected_version: int,
    ) -> None:
        """
        Compare-and-swap update for ``document_reviews`` inside an active transaction.

        Never updates ``original_extracted_json``. Raises
        ``ReviewVersionConflictError`` if ``rowcount != 1``.
        """
        _require_active_tx(conn)
        try:
            cur = conn.execute(
                """
                UPDATE document_reviews
                SET status = ?,
                    effective_data_json = ?,
                    revision_count = ?,
                    version = ?,
                    reviewer_id = ?,
                    reviewer_verified = ?,
                    reason = ?,
                    approved_for_downstream = ?,
                    updated_at = ?
                WHERE review_id = ? AND version = ?
                """,
                (
                    record.status,
                    json.dumps(record.effective_data, sort_keys=True),
                    record.revision_count,
                    record.version,
                    record.reviewer_id,
                    1 if record.reviewer_verified else 0,
                    record.reason,
                    1 if record.approved_for_downstream else 0,
                    record.updated_at,
                    record.review_id,
                    expected_version,
                ),
            )
        except sqlite3.Error as exc:
            raise ReviewPersistenceError(
                "REVIEW_PERSISTENCE_ERROR", f"Failed to update review: {exc}"
            ) from exc

        if cur.rowcount != 1:
            raise ReviewVersionConflictError(record.review_id, expected_version)

    def insert_revision_in_tx(
        self, conn: sqlite3.Connection, revision: ReviewRevision
    ) -> None:
        """Append an immutable ``ReviewRevision`` inside the caller's active transaction."""
        _require_active_tx(conn)
        try:
            conn.execute(
                """
                INSERT INTO document_review_revisions (
                    revision_id, review_id, revision_number, action,
                    actor_id, auth_verified, corrections_json, reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    revision.revision_id,
                    revision.review_id,
                    revision.revision_number,
                    revision.action,
                    revision.actor_id,
                    1 if revision.auth_verified else 0,
                    json.dumps(revision.corrections, sort_keys=True),
                    revision.reason,
                    revision.created_at,
                ),
            )
        except sqlite3.Error as exc:
            raise ReviewPersistenceError(
                "REVIEW_PERSISTENCE_ERROR", f"Failed to insert revision: {exc}"
            ) from exc

    def get_by_review_id(
        self, conn: sqlite3.Connection, review_id: str
    ) -> Optional[DocumentReviewRecord]:
        row = conn.execute(
            "SELECT * FROM document_reviews WHERE review_id = ?",
            (review_id,),
        ).fetchone()
        return _deserialize_review(row) if row is not None else None

    def get_by_document_id(
        self, conn: sqlite3.Connection, document_id: str
    ) -> Optional[DocumentReviewRecord]:
        row = conn.execute(
            "SELECT * FROM document_reviews WHERE document_id = ?",
            (document_id,),
        ).fetchone()
        return _deserialize_review(row) if row is not None else None

    def list_reviews(
        self,
        conn: sqlite3.Connection,
        *,
        allowed_document_types: tuple[DocumentType, ...],
        status: Optional[ReviewStatus] = None,
        related_id: Optional[str] = None,
        limit: int = 50,
    ) -> list[DocumentReviewRecord]:
        if not allowed_document_types:
            return []
        placeholders = ", ".join("?" for _ in allowed_document_types)
        clauses = [f"document_type IN ({placeholders})"]
        params: list[object] = list(allowed_document_types)

        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if related_id is not None:
            clauses.append("related_id = ?")
            params.append(related_id)

        sql = (
            "SELECT * FROM document_reviews WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at ASC, review_id ASC LIMIT ?"
        )
        params.append(int(limit))
        rows = conn.execute(sql, tuple(params)).fetchall()
        return [_deserialize_review(r) for r in rows]

    def list_revisions(
        self, conn: sqlite3.Connection, review_id: str
    ) -> list[ReviewRevision]:
        rows = conn.execute(
            "SELECT * FROM document_review_revisions WHERE review_id = ? ORDER BY revision_number ASC",
            (review_id,),
        ).fetchall()
        return [_deserialize_revision(r) for r in rows]
