"""Tests for M4.3b.2.2 DocumentReviewRepository & atomic review creation."""

from __future__ import annotations

import sqlite3

import pytest
from shared.hr_support.hr.core import CallerContext

from abdelrahman.milestone_1.schemas.m1_schemas import AuthContext
from abdelrahman.milestone_4.document_review import (
    CreateReviewInput,
    DocumentReviewService,
    GetReviewInput,
    ListReviewsInput,
    ReviewAuthorizationError,
)
from abdelrahman.milestone_4.document_review_repository import (
    DocumentReviewRepository,
    DuplicateReviewError,
    ReviewPersistenceError,
)
from abdelrahman.milestone_4.sqlite_audit_sink import AuditPersistenceError, SQLiteAuditSink


class _StaticAuthProvider:
    def __init__(self, auth_ctx: AuthContext) -> None:
        self._auth_ctx = auth_ctx

    def authenticate(self, caller: CallerContext, auth_evidence=None) -> AuthContext:
        return self._auth_ctx


def _finance_service(tmp_path) -> tuple[DocumentReviewService, SQLiteAuditSink, CallerContext]:
    sink = SQLiteAuditSink(tmp_path / "reviews.db")
    provider = _StaticAuthProvider(
        AuthContext(
            actor_id="EMP-010",
            roles=["Finance Manager"],
            verified=True,
            auth_source="test_jwt",
        )
    )
    svc = DocumentReviewService(auth_provider=provider, audit_sink=sink)
    caller = CallerContext(
        user_id="EMP-010",
        role="manager",
        department_id="DPT-04",
        correlation_id="corr-rev-create-1",
    )
    return svc, sink, caller


def test_schema_idempotent_and_preserves_existing_audit_records(tmp_path):
    sink = SQLiteAuditSink(tmp_path / "schema_idem.db")
    prior = sink.log_event(
        correlation_id="corr-prior",
        event_type="request_received",
        status="received",
        summary="existing audit row",
    )

    repo = DocumentReviewRepository()
    repo.init_schema(sink)
    repo.init_schema(sink)  # idempotent second call

    trace = sink.get_trace("corr-prior")
    assert len(trace) == 1
    assert trace[0].event_id == prior.event_id

    conn = sqlite3.connect(str(sink.db_path))
    tables = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table';"
        ).fetchall()
    }
    triggers = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger';"
        ).fetchall()
    }
    conn.close()
    assert {"audit_events", "document_reviews", "document_review_revisions"}.issubset(tables)
    assert {
        "trg_doc_reviews_immutable_original",
        "trg_doc_revisions_no_update",
        "trg_doc_revisions_no_delete",
    }.issubset(triggers)


def test_atomic_creation_writes_review_revision_and_audit_on_same_connection(tmp_path, monkeypatch):
    svc, sink, caller = _finance_service(tmp_path)
    seen_conn_ids: list[int] = []
    orig_insert_rev = svc._repository.insert_review_in_tx
    orig_insert_revn = svc._repository.insert_revision_in_tx
    orig_log_in_tx = sink.log_event_in_tx

    def _wrap_rev(conn, rec):
        seen_conn_ids.append(id(conn))
        return orig_insert_rev(conn, rec)

    def _wrap_revn(conn, rev):
        seen_conn_ids.append(id(conn))
        return orig_insert_revn(conn, rev)

    def _wrap_audit(conn, **kw):
        seen_conn_ids.append(id(conn))
        return orig_log_in_tx(conn, **kw)

    monkeypatch.setattr(svc._repository, "insert_review_in_tx", _wrap_rev)
    monkeypatch.setattr(svc._repository, "insert_revision_in_tx", _wrap_revn)
    monkeypatch.setattr(sink, "log_event_in_tx", _wrap_audit)

    rec = svc.create_review(
        CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
        caller=caller,
    )
    assert rec.status == "pending_review"
    assert rec.revision_count == 1
    assert rec.version == 1
    assert rec.reviewer_id is None
    assert rec.reviewer_verified is False
    assert rec.approved_for_downstream is False
    assert len(seen_conn_ids) == 3 and len(set(seen_conn_ids)) == 1

    # Retrieve by review_id and document_id, and list by related_id
    by_id = svc.get_review(GetReviewInput(review_id=rec.review_id), caller=caller)
    by_doc = svc.get_review(GetReviewInput(document_id="DOC-003"), caller=caller)
    listed = svc.list_reviews(ListReviewsInput(related_id="INV-009"), caller=caller)
    history = svc.get_history(rec.review_id, caller=caller)

    assert by_id is not None and by_id.review_id == rec.review_id
    assert by_doc is not None and by_doc.document_id == "DOC-003"
    assert len(listed) == 1 and listed[0].review_id == rec.review_id
    assert len(history) == 1 and history[0].revision_number == 1 and history[0].action == "created"

    trace = sink.get_trace("corr-rev-create-1")
    assert len(trace) == 1
    assert trace[0].event_type == "document_review_created"
    assert trace[0].actor_id == "EMP-010"
    assert trace[0].auth_verified is True


def test_duplicate_review_rejected_without_extra_revision_or_audit(tmp_path):
    svc, sink, caller = _finance_service(tmp_path)
    svc.create_review(
        CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
        caller=caller,
    )

    caller2 = CallerContext(
        user_id="EMP-010",
        role="manager",
        department_id="DPT-04",
        correlation_id="corr-dup-attempt",
    )
    with pytest.raises(DuplicateReviewError) as exc:
        svc.create_review(
            CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
            caller=caller2,
        )
    assert exc.value.error_code == "DUPLICATE_REVIEW"
    assert sink.get_trace("corr-dup-attempt") == []


def test_atomic_rollback_on_audit_revision_and_review_failures(tmp_path, monkeypatch):
    # 1. Audit failure rolls back review + revision
    svc1, sink1, caller1 = _finance_service(tmp_path / "case1")
    monkeypatch.setattr(
        sink1,
        "log_event_in_tx",
        lambda *_a, **_kw: (_ for _ in ()).throw(AuditPersistenceError("audit failed")),
    )
    with pytest.raises(AuditPersistenceError):
        svc1.create_review(
            CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
            caller=caller1,
        )
    assert svc1.get_review(GetReviewInput(document_id="DOC-003"), caller=caller1) is None
    assert sink1.get_trace("corr-rev-create-1") == []

    # 2. Revision failure rolls back review + audit
    svc2, sink2, caller2 = _finance_service(tmp_path / "case2")
    monkeypatch.setattr(
        svc2._repository,
        "insert_revision_in_tx",
        lambda *_a, **_kw: (_ for _ in ()).throw(ReviewPersistenceError("REV_FAIL", "revision failed")),
    )
    with pytest.raises(ReviewPersistenceError):
        svc2.create_review(
            CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
            caller=caller2,
        )
    assert svc2.get_review(GetReviewInput(document_id="DOC-003"), caller=caller2) is None
    assert sink2.get_trace("corr-rev-create-1") == []

    # 3. Review failure writes neither revision nor audit
    svc3, sink3, caller3 = _finance_service(tmp_path / "case3")
    monkeypatch.setattr(
        svc3._repository,
        "insert_review_in_tx",
        lambda *_a, **_kw: (_ for _ in ()).throw(ReviewPersistenceError("INS_FAIL", "review failed")),
    )
    with pytest.raises(ReviewPersistenceError):
        svc3.create_review(
            CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
            caller=caller3,
        )
    with sink3.transaction() as conn:
        revn_count = conn.execute("SELECT COUNT(*) FROM document_review_revisions;").fetchone()[0]
    assert revn_count == 0
    assert sink3.get_trace("corr-rev-create-1") == []


def test_immutability_triggers_and_corrupt_json_handling(tmp_path):
    svc, sink, caller = _finance_service(tmp_path)
    rec = svc.create_review(
        CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
        caller=caller,
    )

    with sink.transaction() as conn:
        with pytest.raises(sqlite3.DatabaseError, match="original_extracted_json is immutable"):
            conn.execute(
                "UPDATE document_reviews SET original_extracted_json = '{}' WHERE review_id = ?;",
                (rec.review_id,),
            )
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute(
                "UPDATE document_review_revisions SET reason = 'tampered' WHERE review_id = ?;",
                (rec.review_id,),
            )
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute(
                "DELETE FROM document_review_revisions WHERE review_id = ?;",
                (rec.review_id,),
            )

    # Corrupt JSON in persisted row raises CORRUPT_REVIEW_DATA explicitly
    with sink.transaction() as conn:
        conn.execute(
            "UPDATE document_reviews SET effective_data_json = '{bad-json' WHERE review_id = ?;",
            (rec.review_id,),
        )
    with pytest.raises(ReviewPersistenceError) as exc_corrupt:
        svc.get_review(GetReviewInput(review_id=rec.review_id), caller=caller)
    assert exc_corrupt.value.error_code == "CORRUPT_REVIEW_DATA"


def test_missing_record_and_authorization_enforcement(tmp_path):
    svc, sink, caller = _finance_service(tmp_path)
    svc.create_review(
        CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
        caller=caller,
    )
    assert svc.get_review(GetReviewInput(document_id="DOC-999"), caller=caller) is None

    # Unverified caller cannot create, get, or list
    svc_unauth = DocumentReviewService(audit_sink=sink)
    forged = CallerContext(user_id="EMP-010", role="manager", department_id="DPT-04")
    with pytest.raises(ReviewAuthorizationError):
        svc_unauth.create_review(
            CreateReviewInput(document_id="DOC-004", expected_doc_type="invoice"),
            caller=forged,
        )
    with pytest.raises(ReviewAuthorizationError):
        svc_unauth.get_review(GetReviewInput(document_id="DOC-003"), caller=forged)
    with pytest.raises(ReviewAuthorizationError):
        svc_unauth.list_reviews(ListReviewsInput(), caller=forged)

    # Cross-domain HR manager cannot get or list invoice review
    hr_provider = _StaticAuthProvider(
        AuthContext(actor_id="EMP-005", roles=["HR Manager"], verified=True, auth_source="test_jwt")
    )
    svc_hr = DocumentReviewService(auth_provider=hr_provider, audit_sink=sink)
    hr_caller = CallerContext(user_id="EMP-005", role="manager", department_id="DPT-05")
    with pytest.raises(ReviewAuthorizationError) as exc_hr:
        svc_hr.get_review(GetReviewInput(document_id="DOC-003"), caller=hr_caller)
    assert exc_hr.value.error_code == "FORBIDDEN"

    with pytest.raises(ReviewAuthorizationError) as exc_hr_hist:
        svc_hr.get_history(
            svc.get_review(GetReviewInput(document_id="DOC-003"), caller=caller).review_id,
            caller=hr_caller,
        )
    assert exc_hr_hist.value.error_code == "FORBIDDEN"


def test_relative_path_normalization_fk_enforcement_and_audit_privacy(tmp_path, monkeypatch):
    # Relative path normalizes to canonical absolute path regardless of subsequent CWD change
    monkeypatch.chdir(tmp_path)
    sink = SQLiteAuditSink("rel_reviews.db")
    subdir = tmp_path / "sub"
    subdir.mkdir()
    monkeypatch.chdir(subdir)
    assert sink.db_path == (tmp_path / "rel_reviews.db").resolve()

    provider = _StaticAuthProvider(
        AuthContext(actor_id="EMP-010", roles=["Finance Manager"], verified=True, auth_source="test_jwt")
    )
    svc = DocumentReviewService(auth_provider=provider, audit_sink=sink)
    caller = CallerContext(
        user_id="EMP-010",
        role="manager",
        department_id="DPT-04",
        correlation_id="corr-privacy-fk",
    )
    rec = svc.create_review(
        CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
        caller=caller,
    )
    assert rec.document_id == "DOC-003"

    # Foreign-key enforcement rejects revision referencing non-existent review_id
    with sink.transaction() as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO document_review_revisions (
                    revision_id, review_id, revision_number, action,
                    actor_id, auth_verified, corrections_json, reason, created_at
                ) VALUES ('REVN-BAD', 'REV-DOES-NOT-EXIST', 1, 'created', 'EMP-010', 1, '{}', 'test', '2026-01-01T00:00:00Z');
                """
            )

    # Audit metadata excludes raw extracted fields
    ev = sink.get_trace("corr-privacy-fk")[0]
    assert set(ev.audit_metadata.keys()) >= {
        "review_id",
        "document_id",
        "related_id",
        "document_type",
        "revision_number",
        "version",
    }
    for forbidden_key in ("original_extracted", "effective_data", "line_items", "total_amount", "supplier_name"):
        assert forbidden_key not in ev.audit_metadata
