"""Tests for M4.3b.3 Document Review state transitions, concurrency, and atomicity."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from shared.hr_support.hr.core import CallerContext

from abdelrahman.milestone_1.schemas.m1_schemas import AuthContext
from abdelrahman.milestone_4.document_review import (
    CorrectReviewInput,
    CreateReviewInput,
    DocumentReviewService,
    GetReviewInput,
    ResolveReviewInput,
    ReviewAuthorizationError,
    ReviewNotFoundError,
    ReviewStateError,
    ReviewVersionConflictError,
)
from abdelrahman.milestone_4.document_review_repository import ReviewPersistenceError
from abdelrahman.milestone_4.sqlite_audit_sink import AuditPersistenceError, SQLiteAuditSink


class _StaticAuthProvider:
    def __init__(self, auth_ctx: AuthContext) -> None:
        self._auth_ctx = auth_ctx

    def authenticate(self, caller: CallerContext, auth_evidence=None) -> AuthContext:
        return self._auth_ctx


def _finance_svc(tmp_path) -> tuple[DocumentReviewService, SQLiteAuditSink, CallerContext]:
    sink = SQLiteAuditSink(tmp_path / "transitions.db")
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
        correlation_id="corr-init",
    )
    return svc, sink, caller


def test_corrections_preserve_original_leave_reviewer_unset_and_increment_versions(tmp_path):
    svc, sink, caller = _finance_svc(tmp_path)
    created = svc.create_review(
        CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
        caller=caller,
    )
    orig_snapshot = dict(created.original_extracted)

    # 1. pending_review -> corrected
    c1 = svc.correct_review(
        CorrectReviewInput(
            review_id=created.review_id,
            expected_version=1,
            corrections={"supplier_name": "Nile Tech Co", "total_amount": 12500.0},
            reason="OCR misread supplier and total",
            correlation_id="corr-c1",
        ),
        caller=caller,
    )
    assert c1.status == "corrected"
    assert c1.version == 2
    assert c1.revision_count == 2
    assert c1.reviewer_id is None
    assert c1.reviewer_verified is False
    assert c1.approved_for_downstream is False
    assert c1.original_extracted == orig_snapshot
    assert c1.effective_data["supplier_name"] == "Nile Tech Co"
    assert c1.effective_data["total_amount"] == 12500.0

    # 2. corrected -> corrected
    c2 = svc.correct_review(
        CorrectReviewInput(
            review_id=created.review_id,
            expected_version=2,
            corrections={"invoice_number": "INV-009"},
            reason="Add normalized invoice number",
            correlation_id="corr-c2",
        ),
        caller=caller,
    )
    assert c2.status == "corrected"
    assert c2.version == 3
    assert c2.revision_count == 3
    assert c2.reviewer_id is None
    assert c2.original_extracted == orig_snapshot

    history = svc.get_history(created.review_id, caller=caller)
    assert [h.revision_number for h in history] == [1, 2, 3]
    assert [h.action for h in history] == ["created", "corrected", "corrected"]
    assert history[1].actor_id == "EMP-010"
    assert history[1].auth_verified is True

    # Audit event excludes raw correction values
    ev_c1 = sink.get_trace("corr-c1")[0]
    assert ev_c1.event_type == "document_review_corrected"
    assert ev_c1.audit_metadata["old_version"] == 1
    assert ev_c1.audit_metadata["new_version"] == 2
    assert "Nile Tech Co" not in str(ev_c1.audit_metadata)
    assert "12500" not in str(ev_c1.audit_metadata)


def test_approve_and_reject_from_pending_and_corrected_and_terminal_locks(tmp_path):
    svc, sink, caller = _finance_svc(tmp_path)

    # Approve directly from pending_review
    r_pending = svc.create_review(
        CreateReviewInput(document_id="DOC-001", related_id="INV-003", expected_doc_type="invoice"),
        caller=caller,
    )
    approved1 = svc.resolve_review(
        ResolveReviewInput(
            review_id=r_pending.review_id,
            expected_version=1,
            decision="approved",
            reason="Verified against PO",
            correlation_id="corr-app-1",
        ),
        caller=caller,
    )
    assert approved1.status == "approved"
    assert approved1.version == 2
    assert approved1.revision_count == 2
    assert approved1.reviewer_id == "EMP-010"
    assert approved1.reviewer_verified is True
    assert approved1.approved_for_downstream is True

    # Terminal state: approved cannot be corrected or resolved again
    with pytest.raises(ReviewStateError):
        svc.correct_review(
            CorrectReviewInput(
                review_id=r_pending.review_id,
                expected_version=2,
                corrections={"supplier_name": "Nope"},
                reason="after approve",
            ),
            caller=caller,
        )
    with pytest.raises(ReviewStateError):
        svc.resolve_review(
            ResolveReviewInput(
                review_id=r_pending.review_id,
                expected_version=2,
                decision="rejected",
                reason="re-resolve",
            ),
            caller=caller,
        )

    # Approve from corrected
    r_corr = svc.create_review(
        CreateReviewInput(document_id="DOC-002", related_id="INV-005", expected_doc_type="invoice"),
        caller=caller,
    )
    r_corr = svc.correct_review(
        CorrectReviewInput(
            review_id=r_corr.review_id,
            expected_version=1,
            corrections={"total_amount": 5000.0},
            reason="Fix total",
        ),
        caller=caller,
    )
    approved2 = svc.resolve_review(
        ResolveReviewInput(
            review_id=r_corr.review_id,
            expected_version=2,
            decision="approved",
            reason="Approved after correction",
        ),
        caller=caller,
    )
    assert approved2.approved_for_downstream is True
    assert approved2.version == 3

    # Reject from pending_review and from corrected
    r_rej1 = svc.create_review(
        CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
        caller=caller,
    )
    rej1 = svc.resolve_review(
        ResolveReviewInput(
            review_id=r_rej1.review_id,
            expected_version=1,
            decision="rejected",
            reason="Illegible scan",
        ),
        caller=caller,
    )
    assert rej1.status == "rejected"
    assert rej1.approved_for_downstream is False
    assert rej1.reviewer_id == "EMP-010"
    with pytest.raises(ReviewStateError):
        svc.resolve_review(
            ResolveReviewInput(
                review_id=r_rej1.review_id,
                expected_version=2,
                decision="approved",
                reason="reopen attempt",
            ),
            caller=caller,
        )


def test_authorization_failures_and_not_found_and_stale_version(tmp_path):
    svc, sink, caller = _finance_svc(tmp_path)
    rec = svc.create_review(
        CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
        caller=caller,
    )

    with pytest.raises(ReviewNotFoundError):
        svc.correct_review(
            CorrectReviewInput(
                review_id="REV-MISSING",
                expected_version=1,
                corrections={"total_amount": 10.0},
                reason="missing",
            ),
            caller=caller,
        )

    with pytest.raises(ReviewVersionConflictError):
        svc.resolve_review(
            ResolveReviewInput(
                review_id=rec.review_id,
                expected_version=99,
                decision="approved",
                reason="stale version",
            ),
            caller=caller,
        )

    # Unverified caller fails closed
    svc_unauth = DocumentReviewService(audit_sink=sink)
    with pytest.raises(ReviewAuthorizationError):
        svc_unauth.resolve_review(
            ResolveReviewInput(
                review_id=rec.review_id,
                expected_version=1,
                decision="approved",
                reason="unauth",
            ),
            caller=caller,
        )

    # Wrong domain (HR Manager on invoice) fails closed
    hr_provider = _StaticAuthProvider(
        AuthContext(actor_id="EMP-005", roles=["HR Manager"], verified=True, auth_source="test_jwt")
    )
    svc_hr = DocumentReviewService(auth_provider=hr_provider, audit_sink=sink)
    hr_caller = CallerContext(user_id="EMP-005", role="manager", department_id="DPT-05")
    with pytest.raises(ReviewAuthorizationError) as exc_hr:
        svc_hr.correct_review(
            CorrectReviewInput(
                review_id=rec.review_id,
                expected_version=1,
                corrections={"total_amount": 1.0},
                reason="wrong domain",
            ),
            caller=hr_caller,
        )
    assert exc_hr.value.error_code == "FORBIDDEN"


def test_concurrent_updates_same_expected_version_only_one_succeeds(tmp_path):
    svc, _sink, caller = _finance_svc(tmp_path)
    rec = svc.create_review(
        CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
        caller=caller,
    )

    def _attempt(idx: int) -> str:
        try:
            svc.correct_review(
                CorrectReviewInput(
                    review_id=rec.review_id,
                    expected_version=1,
                    corrections={"total_amount": 100.0 + idx},
                    reason=f"concurrent attempt {idx}",
                    correlation_id=f"corr-conc-{idx}",
                ),
                caller=caller,
            )
            return "ok"
        except ReviewVersionConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(_attempt, [1, 2]))

    assert sorted(outcomes) == ["conflict", "ok"]
    latest = svc.get_review(GetReviewInput(review_id=rec.review_id), caller=caller)
    assert latest is not None
    assert latest.version == 2
    assert latest.revision_count == 2


def test_atomic_rollback_on_update_revision_and_audit_failures(tmp_path, monkeypatch):
    svc, sink, caller = _finance_svc(tmp_path)
    rec = svc.create_review(
        CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
        caller=caller,
    )

    # 1. Audit failure rolls back review update + revision
    orig_log = sink.log_event_in_tx
    monkeypatch.setattr(
        sink,
        "log_event_in_tx",
        lambda *_a, **_kw: (_ for _ in ()).throw(AuditPersistenceError("audit fail")),
    )
    with pytest.raises(AuditPersistenceError):
        svc.resolve_review(
            ResolveReviewInput(
                review_id=rec.review_id,
                expected_version=1,
                decision="approved",
                reason="should rollback",
                correlation_id="corr-rb-audit",
            ),
            caller=caller,
        )
    monkeypatch.setattr(sink, "log_event_in_tx", orig_log)
    after_audit_fail = svc.get_review(GetReviewInput(review_id=rec.review_id), caller=caller)
    assert after_audit_fail.status == "pending_review" and after_audit_fail.version == 1
    assert len(svc.get_history(rec.review_id, caller=caller)) == 1
    assert sink.get_trace("corr-rb-audit") == []

    # 2. Revision failure rolls back review update + audit
    orig_revn = svc._repository.insert_revision_in_tx
    monkeypatch.setattr(
        svc._repository,
        "insert_revision_in_tx",
        lambda *_a, **_kw: (_ for _ in ()).throw(ReviewPersistenceError("REV_FAIL", "rev fail")),
    )
    with pytest.raises(ReviewPersistenceError):
        svc.correct_review(
            CorrectReviewInput(
                review_id=rec.review_id,
                expected_version=1,
                corrections={"total_amount": 999.0},
                reason="should rollback",
                correlation_id="corr-rb-revn",
            ),
            caller=caller,
        )
    monkeypatch.setattr(svc._repository, "insert_revision_in_tx", orig_revn)
    after_revn_fail = svc.get_review(GetReviewInput(review_id=rec.review_id), caller=caller)
    assert after_revn_fail.status == "pending_review" and after_revn_fail.version == 1
    assert sink.get_trace("corr-rb-revn") == []

    # 3. Review update failure writes neither revision nor audit
    monkeypatch.setattr(
        svc._repository,
        "update_review_in_tx",
        lambda *_a, **_kw: (_ for _ in ()).throw(ReviewPersistenceError("UPD_FAIL", "upd fail")),
    )
    with pytest.raises(ReviewPersistenceError):
        svc.resolve_review(
            ResolveReviewInput(
                review_id=rec.review_id,
                expected_version=1,
                decision="rejected",
                reason="should rollback",
                correlation_id="corr-rb-upd",
            ),
            caller=caller,
        )
    assert len(svc.get_history(rec.review_id, caller=caller)) == 1
    assert sink.get_trace("corr-rb-upd") == []
