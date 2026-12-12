"""Focused tests for M4.3c Phase 1: DocumentReviewService.get_approved_invoice_for_reconciliation."""

from __future__ import annotations

import json

import pytest
from shared.hr_support.hr.core import CallerContext

from abdelrahman.milestone_1.schemas.m1_schemas import AuthContext
from abdelrahman.milestone_4.document_review import (
    ApprovedInvoiceReview,
    CorrectReviewInput,
    CreateReviewInput,
    DocumentReviewService,
    ResolveReviewInput,
    ReviewAuthorizationError,
    ReviewGateError,
)
from abdelrahman.milestone_4.sqlite_audit_sink import SQLiteAuditSink


class _StaticAuthProvider:
    def __init__(self, auth_ctx: AuthContext) -> None:
        self._auth_ctx = auth_ctx

    def authenticate(self, caller: CallerContext, auth_evidence=None) -> AuthContext:
        return self._auth_ctx


def _finance_manager_caller() -> CallerContext:
    return CallerContext(
        user_id="EMP-010",
        role="manager",
        department_id="DPT-04",
        correlation_id="corr-m43c-p1",
    )


def _finance_service(tmp_path) -> tuple[DocumentReviewService, SQLiteAuditSink, CallerContext]:
    sink = SQLiteAuditSink(tmp_path / "gate.db")
    provider = _StaticAuthProvider(
        AuthContext(
            actor_id="EMP-010",
            roles=["Finance Manager"],
            verified=True,
            auth_source="test_jwt",
        )
    )
    svc = DocumentReviewService(auth_provider=provider, audit_sink=sink)
    return svc, sink, _finance_manager_caller()


def _create_and_approve_invoice(
    svc: DocumentReviewService,
    caller: CallerContext,
    *,
    document_id: str = "DOC-003",
    related_id: str = "INV-009",
    corrections: dict | None = None,
):
    created = svc.create_review(
        CreateReviewInput(
            document_id=document_id,
            related_id=related_id,
            expected_doc_type="invoice",
        ),
        caller=caller,
    )
    current = created
    if corrections:
        current = svc.correct_review(
            CorrectReviewInput(
                review_id=created.review_id,
                expected_version=current.version,
                corrections=corrections,
                reason="Apply verified invoice corrections",
            ),
            caller=caller,
        )
    approved = svc.resolve_review(
        ResolveReviewInput(
            review_id=created.review_id,
            expected_version=current.version,
            decision="approved",
            reason="Approved for reconciliation",
        ),
        caller=caller,
    )
    return created, approved


def test_gate_rejects_missing_trusted_provider(tmp_path):
    svc, sink, caller = _finance_service(tmp_path)
    _create_and_approve_invoice(svc, caller)

    svc_no_auth = DocumentReviewService(audit_sink=sink)
    with pytest.raises(ReviewAuthorizationError) as exc_info:
        svc_no_auth.get_approved_invoice_for_reconciliation(
            "DOC-003", "INV-009", caller=caller
        )
    assert exc_info.value.error_code == "UNVERIFIED_CALLER"


def test_gate_rejects_unverified_caller(tmp_path):
    svc, sink, caller = _finance_service(tmp_path)
    _create_and_approve_invoice(svc, caller)

    unverified_provider = _StaticAuthProvider(
        AuthContext(
            actor_id="EMP-010",
            roles=["Finance Manager"],
            verified=False,
            auth_source="spoofed",
        )
    )
    svc_unverified = DocumentReviewService(auth_provider=unverified_provider, audit_sink=sink)
    with pytest.raises(ReviewAuthorizationError) as exc_info:
        svc_unverified.get_approved_invoice_for_reconciliation(
            "DOC-003", "INV-009", caller=caller
        )
    assert exc_info.value.error_code == "UNVERIFIED_CALLER"


def test_gate_rejects_inactive_or_missing_employee(tmp_path, monkeypatch):
    svc, sink, caller = _finance_service(tmp_path)
    _create_and_approve_invoice(svc, caller)

    monkeypatch.setattr(
        "abdelrahman.milestone_3.context_bridge.lookup_employee_profile",
        lambda _actor_id: {
            "employee_id": "EMP-010",
            "department_id": "DPT-04",
            "department_domain": "finance",
            "role": "manager",
            "active": False,
        },
    )
    with pytest.raises(ReviewAuthorizationError) as exc_info:
        svc.get_approved_invoice_for_reconciliation("DOC-003", "INV-009", caller=caller)
    assert exc_info.value.error_code == "INACTIVE_ACTOR"


@pytest.mark.parametrize(
    "actor_id,dept_id,roles",
    [
        ("EMP-002", "DPT-02", ["Procurement Officer"]),  # non-manager in procurement
        ("EMP-001", "DPT-01", ["Sales Rep"]),  # non-manager in sales
        ("EMP-005", "DPT-05", ["HR Manager"]),  # manager in HR (wrong domain)
    ],
)
def test_gate_rejects_unauthorized_role_or_domain(tmp_path, actor_id, dept_id, roles):
    svc, sink, caller = _finance_service(tmp_path)
    _create_and_approve_invoice(svc, caller)

    bad_provider = _StaticAuthProvider(
        AuthContext(actor_id=actor_id, roles=roles, verified=True, auth_source="test_jwt")
    )
    svc_bad = DocumentReviewService(auth_provider=bad_provider, audit_sink=sink)
    # Even if caller spoofs role='manager' and department_id='DPT-04', employees.csv rules
    spoofed_caller = CallerContext(
        user_id=actor_id,
        role="manager",
        department_id="DPT-04",
        correlation_id="corr-spoof",
    )
    with pytest.raises(ReviewAuthorizationError) as exc_info:
        svc_bad.get_approved_invoice_for_reconciliation(
            "DOC-003", "INV-009", caller=spoofed_caller
        )
    assert exc_info.value.error_code == "FORBIDDEN"


def test_gate_rejects_missing_review(tmp_path):
    svc, _sink, caller = _finance_service(tmp_path)
    with pytest.raises(ReviewGateError) as exc_info:
        svc.get_approved_invoice_for_reconciliation("DOC-999", "INV-999", caller=caller)
    assert exc_info.value.error_code == "REVIEW_MISSING"


def test_gate_rejects_wrong_invoice_association(tmp_path):
    svc, _sink, caller = _finance_service(tmp_path)
    _create_and_approve_invoice(svc, caller, document_id="DOC-003", related_id="INV-009")

    with pytest.raises(ReviewGateError) as exc_info:
        svc.get_approved_invoice_for_reconciliation("DOC-003", "INV-999", caller=caller)
    assert exc_info.value.error_code == "INVOICE_ASSOCIATION_MISMATCH"


def test_gate_rejects_document_id_mismatch_if_row_tampered(tmp_path, monkeypatch):
    svc, _sink, caller = _finance_service(tmp_path)
    _created, approved = _create_and_approve_invoice(svc, caller)
    mismatched = approved.model_copy(update={"document_id": "DOC-OTHER"})
    monkeypatch.setattr(svc._repository, "get_by_document_id", lambda _conn, _doc: mismatched)

    with pytest.raises(ReviewGateError) as exc_info:
        svc.get_approved_invoice_for_reconciliation("DOC-003", "INV-009", caller=caller)
    assert exc_info.value.error_code == "DOCUMENT_ID_MISMATCH"


def test_gate_rejects_non_invoice_document(tmp_path):
    svc, _sink, caller = _finance_service(tmp_path)
    created = svc.create_review(
        CreateReviewInput(
            document_id="DOC-C001",
            related_id="CTR-001",
            expected_doc_type="contract",
        ),
        caller=caller,
    )
    svc.resolve_review(
        ResolveReviewInput(
            review_id=created.review_id,
            expected_version=1,
            decision="approved",
            reason="Approve contract",
        ),
        caller=caller,
    )
    with pytest.raises(ReviewGateError) as exc_info:
        svc.get_approved_invoice_for_reconciliation("DOC-C001", "CTR-001", caller=caller)
    assert exc_info.value.error_code == "NON_INVOICE_DOCUMENT"


def test_gate_rejects_non_approved_statuses(tmp_path):
    svc, _sink, caller = _finance_service(tmp_path)
    created = svc.create_review(
        CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice"),
        caller=caller,
    )
    with pytest.raises(ReviewGateError) as exc_info:
        svc.get_approved_invoice_for_reconciliation("DOC-003", "INV-009", caller=caller)
    assert exc_info.value.error_code == "REVIEW_NOT_APPROVED"

    corrected = svc.correct_review(
        CorrectReviewInput(
            review_id=created.review_id,
            expected_version=1,
            corrections={"total_amount": 1500.0},
            reason="Fix amount",
        ),
        caller=caller,
    )
    with pytest.raises(ReviewGateError) as exc_info:
        svc.get_approved_invoice_for_reconciliation("DOC-003", "INV-009", caller=caller)
    assert exc_info.value.error_code == "REVIEW_NOT_APPROVED"

    svc.resolve_review(
        ResolveReviewInput(
            review_id=created.review_id,
            expected_version=corrected.version,
            decision="rejected",
            reason="Reject invalid invoice",
        ),
        caller=caller,
    )
    with pytest.raises(ReviewGateError) as exc_info:
        svc.get_approved_invoice_for_reconciliation("DOC-003", "INV-009", caller=caller)
    assert exc_info.value.error_code == "REVIEW_NOT_APPROVED"


@pytest.mark.parametrize(
    "tamper_sql",
    [
        "UPDATE document_reviews SET approved_for_downstream = 0 WHERE review_id = ?",
        "UPDATE document_reviews SET reviewer_verified = 0 WHERE review_id = ?",
        "UPDATE document_reviews SET reviewer_id = NULL WHERE review_id = ?",
    ],
)
def test_gate_rejects_incomplete_approval_metadata(tmp_path, tamper_sql):
    svc, sink, caller = _finance_service(tmp_path)
    _created, approved = _create_and_approve_invoice(svc, caller)

    with sink.transaction() as conn:
        conn.execute(tamper_sql, (approved.review_id,))

    with pytest.raises(ReviewGateError) as exc_info:
        svc.get_approved_invoice_for_reconciliation("DOC-003", "INV-009", caller=caller)
    assert exc_info.value.error_code == "INCOMPLETE_APPROVAL_METADATA"


@pytest.mark.parametrize(
    "bad_payload",
    [
        {},
        {"invoice_number": "INV-009", "confidence_score": 0.9, "total_amount": -10.0},
        {"invoice_number": "INV-009"},  # missing required confidence_score
    ],
)
def test_gate_rejects_missing_or_malformed_effective_data(tmp_path, bad_payload):
    svc, sink, caller = _finance_service(tmp_path)
    _created, approved = _create_and_approve_invoice(svc, caller)

    with sink.transaction() as conn:
        conn.execute(
            "UPDATE document_reviews SET effective_data_json = ? WHERE review_id = ?",
            (json.dumps(bad_payload), approved.review_id),
        )

    with pytest.raises(ReviewGateError) as exc_info:
        svc.get_approved_invoice_for_reconciliation("DOC-003", "INV-009", caller=caller)
    assert exc_info.value.error_code == "INVALID_EFFECTIVE_DATA"


def test_gate_returns_effective_data_not_original_extracted(tmp_path):
    svc, sink, caller = _finance_service(tmp_path)
    created, approved = _create_and_approve_invoice(
        svc,
        caller,
        corrections={"supplier_name": "Corrected Supplier LLC", "total_amount": 4321.5},
    )
    assert created.original_extracted["supplier_name"] != "Corrected Supplier LLC"

    tx_calls = 0
    orig_tx = sink.transaction

    def _counting_tx():
        nonlocal tx_calls
        tx_calls += 1
        return orig_tx()

    sink.transaction = _counting_tx  # type: ignore[method-assign]

    res = svc.get_approved_invoice_for_reconciliation("DOC-003", "INV-009", caller=caller)
    assert isinstance(res, ApprovedInvoiceReview)
    assert tx_calls == 1
    assert res.review_id == approved.review_id
    assert res.document_id == "DOC-003"
    assert res.invoice_id == "INV-009"
    assert res.version == 3
    assert res.reviewer_id == "EMP-010"
    assert res.effective_data["supplier_name"] == "Corrected Supplier LLC"
    assert res.effective_data["total_amount"] == 4321.5
    assert res.effective_data != created.original_extracted


# ---------------------------------------------------------------------------
# Phase 2 — M2 Invoice Reconciliation Integration Tests
# ---------------------------------------------------------------------------


def _reconcile_imports():
    from abdelrahman.milestone_1.utils.dataset_loader import load_dataset_records
    from abdelrahman.milestone_2.schemas.invoice_schemas import (
        InvoiceLineInput,
        InvoiceOverrideInput,
        ReconcileInvoiceInput,
    )
    from abdelrahman.milestone_2.tools import invoice_tools
    from abdelrahman.milestone_2.tools.invoice_tools import reconcile_supplier_invoice

    return (
        load_dataset_records,
        InvoiceLineInput,
        InvoiceOverrideInput,
        ReconcileInvoiceInput,
        invoice_tools,
        reconcile_supplier_invoice,
    )


def test_m2_legacy_csv_non_review_invoice_preserves_behavior():
    _, _, _, ReconcileInvoiceInput, _, reconcile_supplier_invoice = _reconcile_imports()
    res = reconcile_supplier_invoice(
        ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
    )
    assert res.status == "success"
    assert res.data["review_status"] == "pass"
    assert res.data["approved_review_id"] is None
    assert res.data["approved_review_version"] is None
    assert res.data["approved_reviewer_id"] is None


def test_m2_csv_review_required_without_service_returns_needs_review():
    _, _, _, ReconcileInvoiceInput, _, reconcile_supplier_invoice = _reconcile_imports()
    res = reconcile_supplier_invoice(
        ReconcileInvoiceInput(invoice_id="INV-009", caller_roles=["Accounts Payable"])
    )
    assert res.status == "needs_review"
    assert res.error_code == "REVIEW_REQUIRED"
    assert res.data["approved_review_id"] is None


def test_m2_csv_review_required_with_unverified_caller_fails_closed(tmp_path):
    _, _, _, ReconcileInvoiceInput, _, reconcile_supplier_invoice = _reconcile_imports()
    svc, sink, caller = _finance_service(tmp_path)
    _create_and_approve_invoice(svc, caller, document_id="DOC-003", related_id="INV-009")

    unverified_provider = _StaticAuthProvider(
        AuthContext(actor_id="EMP-010", roles=["Finance Manager"], verified=False)
    )
    svc_unverified = DocumentReviewService(auth_provider=unverified_provider, audit_sink=sink)

    res = reconcile_supplier_invoice(
        ReconcileInvoiceInput(invoice_id="INV-009", caller_roles=["Finance Manager"]),
        review_service=svc_unverified,
        caller=caller,
    )
    assert res.status == "needs_review"
    assert res.error_code == "UNVERIFIED_CALLER"
    assert res.data["approved_review_id"] is None


def test_m2_approved_persisted_review_passes_and_populates_provenance(tmp_path, monkeypatch):
    (
        real_loader,
        _,
        _,
        ReconcileInvoiceInput,
        invoice_tools,
        reconcile_supplier_invoice,
    ) = _reconcile_imports()

    # Patch INV-005 in documents.csv to require review, while keeping PO-005/SUP-007/GR-005 clean
    def _patched_loader(name: str):
        rows = [dict(r) for r in real_loader(name)]
        if name == "documents":
            for r in rows:
                if r.get("document_id") == "DOC-002":
                    r["needs_review"] = "True"
                    r["confidence"] = "0.70"
        return rows

    monkeypatch.setattr(invoice_tools, "load_dataset_records", _patched_loader)

    svc, _sink, caller = _finance_service(tmp_path)
    _created, approved = _create_and_approve_invoice(
        svc,
        caller,
        document_id="DOC-002",
        related_id="INV-005",
        corrections={
            "invoice_number": "INV-005",
            "supplier_name": "Supplier 007",
            "po_reference": "PO-005",
            "contract_reference": "CTR-001",
            "total_amount": 9403.0,
            "currency": "EGP",
            "line_items": [{"product_name": "Product 014", "quantity": 100, "unit_price": 94.03}],
        },
    )

    res = reconcile_supplier_invoice(
        ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Finance Manager"]),
        review_service=svc,
        caller=caller,
    )
    assert res.status == "success"
    assert res.data["review_status"] == "pass"
    assert res.data["approved_review_id"] == approved.review_id
    assert res.data["approved_review_version"] == approved.version
    assert res.data["approved_reviewer_id"] == "EMP-010"
    assert res.data["matched_identifiers"].get("contract_reference") == "CTR-001"


@pytest.mark.parametrize(
    "needs_review_flag,confidence",
    [(False, 0.80), (None, 0.95), (False, 0.99)],
)
def test_m2_override_cannot_bypass_review(monkeypatch, needs_review_flag, confidence):
    (
        real_loader,
        InvoiceLineInput,
        InvoiceOverrideInput,
        ReconcileInvoiceInput,
        invoice_tools,
        reconcile_supplier_invoice,
    ) = _reconcile_imports()
    monkeypatch.setattr(
        invoice_tools,
        "load_dataset_records",
        lambda name: [r for r in real_loader(name) if r.get("invoice_id") != "INV-005"]
        if name == "invoices"
        else real_loader(name),
    )
    res = reconcile_supplier_invoice(
        ReconcileInvoiceInput(
            invoice_id="INV-BYPASS-005",
            caller_roles=["Accounts Payable"],
            invoice_data=InvoiceOverrideInput(
                po_id="PO-005",
                supplier_id="SUP-007",
                invoice_amount=9403.0,
                currency="EGP",
                status="matched",
                needs_review=needs_review_flag,
                extracted_confidence=confidence,
                line_items=[InvoiceLineInput(sku="SKU-014", quantity=100, unit_price=94.03)],
            ),
        )
    )
    assert res.status == "needs_review"
    assert res.error_code == "REVIEW_REQUIRED"
    assert res.data["approved_review_id"] is None


def test_m2_override_values_cannot_replace_approved_effective_data(tmp_path):
    (
        _,
        InvoiceLineInput,
        InvoiceOverrideInput,
        ReconcileInvoiceInput,
        _,
        reconcile_supplier_invoice,
    ) = _reconcile_imports()
    svc, _sink, caller = _finance_service(tmp_path)
    _created, approved = _create_and_approve_invoice(
        svc,
        caller,
        document_id="DOC-002",
        related_id="INV-005",
        corrections={
            "invoice_number": "INV-005",
            "supplier_name": "Supplier 007",
            "po_reference": "PO-005",
            "total_amount": 9403.0,
            "currency": "EGP",
            "line_items": [{"sku": "SKU-014", "quantity": 100, "unit_price": 94.03}],
        },
    )

    # Caller tries to inject a different PO, supplier, amount, and line item via InvoiceOverrideInput
    res = reconcile_supplier_invoice(
        ReconcileInvoiceInput(
            invoice_id="INV-005",
            caller_roles=["Finance Manager"],
            invoice_data=InvoiceOverrideInput(
                po_id="PO-999",
                supplier_id="SUP-001",
                invoice_amount=1.0,
                currency="USD",
                needs_review=False,
                extracted_confidence=0.99,
                line_items=[InvoiceLineInput(sku="SKU-999", quantity=1, unit_price=1.0)],
            ),
        ),
        review_service=svc,
        caller=caller,
    )
    assert res.data["po_id"] == "PO-005"
    assert res.data["supplier_id"] == "SUP-007"
    assert res.data["invoice_amount"] == 9403.0
    assert res.data["currency"] == "EGP"
    assert res.data["approved_review_id"] == approved.review_id
    assert res.data["approved_review_version"] == approved.version
    assert res.data["approved_reviewer_id"] == "EMP-010"


def test_m2_ambiguous_supplier_mapping_rejected(tmp_path, monkeypatch):
    (
        real_loader,
        _,
        _,
        ReconcileInvoiceInput,
        invoice_tools,
        reconcile_supplier_invoice,
    ) = _reconcile_imports()

    def _dup_supplier_loader(name: str):
        rows = [dict(r) for r in real_loader(name)]
        if name == "suppliers":
            rows.append(
                {
                    "supplier_id": "SUP-999",
                    "supplier_name": "Supplier 007",
                    "country": "Egypt",
                    "rating": "4.0",
                    "reliability_score": "0.8",
                    "quality_score": "0.8",
                    "active": "True",
                }
            )
        elif name == "documents":
            for r in rows:
                if r.get("document_id") == "DOC-002":
                    r["needs_review"] = "True"
        return rows

    monkeypatch.setattr(invoice_tools, "load_dataset_records", _dup_supplier_loader)
    svc, _sink, caller = _finance_service(tmp_path)
    _create_and_approve_invoice(
        svc,
        caller,
        document_id="DOC-002",
        related_id="INV-005",
        corrections={
            "invoice_number": "INV-005",
            "supplier_name": "Supplier 007",
            "po_reference": "PO-005",
            "total_amount": 9403.0,
            "currency": "EGP",
        },
    )

    res = reconcile_supplier_invoice(
        ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Finance Manager"]),
        review_service=svc,
        caller=caller,
    )
    assert res.status == "needs_review"
    assert res.error_code == "AMBIGUOUS_SUPPLIER"


def test_m2_invalid_po_mapping_rejected(tmp_path, monkeypatch):
    (
        real_loader,
        _,
        _,
        ReconcileInvoiceInput,
        invoice_tools,
        reconcile_supplier_invoice,
    ) = _reconcile_imports()

    def _needs_rev_loader(name: str):
        rows = [dict(r) for r in real_loader(name)]
        if name == "documents":
            for r in rows:
                if r.get("document_id") == "DOC-002":
                    r["needs_review"] = "True"
        return rows

    monkeypatch.setattr(invoice_tools, "load_dataset_records", _needs_rev_loader)
    svc, _sink, caller = _finance_service(tmp_path)
    _create_and_approve_invoice(
        svc,
        caller,
        document_id="DOC-002",
        related_id="INV-005",
        corrections={"po_reference": "PO-DOES-NOT-EXIST"},
    )

    res = reconcile_supplier_invoice(
        ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Finance Manager"]),
        review_service=svc,
        caller=caller,
    )
    assert res.status == "needs_review"
    assert res.error_code == "INVALID_PO_MAPPING"


def test_m2_invalid_line_item_mapping_rejected(tmp_path, monkeypatch):
    (
        real_loader,
        _,
        _,
        ReconcileInvoiceInput,
        invoice_tools,
        reconcile_supplier_invoice,
    ) = _reconcile_imports()

    def _needs_rev_loader(name: str):
        rows = [dict(r) for r in real_loader(name)]
        if name == "documents":
            for r in rows:
                if r.get("document_id") == "DOC-002":
                    r["needs_review"] = "True"
        return rows

    monkeypatch.setattr(invoice_tools, "load_dataset_records", _needs_rev_loader)
    svc, _sink, caller = _finance_service(tmp_path)
    _create_and_approve_invoice(
        svc,
        caller,
        document_id="DOC-002",
        related_id="INV-005",
        corrections={
            "line_items": [{"product_name": "Unknown Nonexistent Product", "quantity": 5, "unit_price": 10.0}],
        },
    )

    res = reconcile_supplier_invoice(
        ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Finance Manager"]),
        review_service=svc,
        caller=caller,
    )
    assert res.status == "needs_review"
    assert res.error_code == "INVALID_LINE_ITEM"


def test_m2_currency_mismatch_in_approved_review_rejected(tmp_path, monkeypatch):
    (
        real_loader,
        _,
        _,
        ReconcileInvoiceInput,
        invoice_tools,
        reconcile_supplier_invoice,
    ) = _reconcile_imports()

    def _needs_rev_loader(name: str):
        rows = [dict(r) for r in real_loader(name)]
        if name == "documents":
            for r in rows:
                if r.get("document_id") == "DOC-002":
                    r["needs_review"] = "True"
        return rows

    monkeypatch.setattr(invoice_tools, "load_dataset_records", _needs_rev_loader)
    svc, _sink, caller = _finance_service(tmp_path)
    _create_and_approve_invoice(
        svc,
        caller,
        document_id="DOC-002",
        related_id="INV-005",
        corrections={
            "invoice_number": "INV-005",
            "supplier_name": "Supplier 007",
            "po_reference": "PO-005",
            "total_amount": 9403.0,
            "currency": "USD",
        },
    )

    res = reconcile_supplier_invoice(
        ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Finance Manager"]),
        review_service=svc,
        caller=caller,
    )
    assert res.status == "needs_review"
    assert res.data["currency_mismatch"] is True
    assert res.error_code == "CURRENCY_MISMATCH"


@pytest.mark.parametrize("valid_conf", [0.0, 0.8, 1.0])
def test_m2_effective_confidence_valid_bounds_pass(tmp_path, monkeypatch, valid_conf):
    (
        real_loader,
        _,
        _,
        ReconcileInvoiceInput,
        invoice_tools,
        reconcile_supplier_invoice,
    ) = _reconcile_imports()
    from abdelrahman.milestone_4.document_review import ApprovedInvoiceReview

    def _needs_rev_loader(name: str):
        rows = [dict(r) for r in real_loader(name)]
        if name == "documents":
            for r in rows:
                if r.get("document_id") == "DOC-002":
                    r["needs_review"] = "True"
                    r["confidence"] = "0.70"
        return rows

    monkeypatch.setattr(invoice_tools, "load_dataset_records", _needs_rev_loader)

    class _StubReviewService:
        def get_approved_invoice_for_reconciliation(self, document_id, invoice_id, *, caller):
            return ApprovedInvoiceReview(
                review_id="REV-CONF-OK",
                document_id=document_id,
                invoice_id=invoice_id,
                version=2,
                reviewer_id="EMP-010",
                effective_data={
                    "invoice_number": "INV-005",
                    "supplier_name": "Supplier 007",
                    "po_reference": "PO-005",
                    "total_amount": 9403.0,
                    "currency": "EGP",
                    "confidence_score": valid_conf,
                },
            )

    res = reconcile_supplier_invoice(
        ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Finance Manager"]),
        review_service=_StubReviewService(),
        caller=_finance_manager_caller(),
    )
    assert res.status == "success"
    assert res.data["review_status"] == "pass"
    assert res.data["extracted_confidence"] == valid_conf
    assert res.data["approved_review_id"] == "REV-CONF-OK"


@pytest.mark.parametrize(
    "bad_conf",
    [True, False, float("nan"), float("inf"), float("-inf"), -0.01, 1.01],
)
@pytest.mark.parametrize("use_override", [False, True])
def test_m2_effective_confidence_invalid_rejected_both_paths(
    monkeypatch, bad_conf, use_override
):
    (
        real_loader,
        InvoiceLineInput,
        InvoiceOverrideInput,
        ReconcileInvoiceInput,
        invoice_tools,
        reconcile_supplier_invoice,
    ) = _reconcile_imports()
    from abdelrahman.milestone_4.document_review import ApprovedInvoiceReview

    def _needs_rev_loader(name: str):
        rows = [dict(r) for r in real_loader(name)]
        if use_override and name == "invoices":
            rows = [r for r in rows if r.get("invoice_id") != "INV-005"]
        elif name == "documents":
            for r in rows:
                if r.get("document_id") == "DOC-002":
                    r["needs_review"] = "True"
                    r["confidence"] = "0.70"
        return rows

    monkeypatch.setattr(invoice_tools, "load_dataset_records", _needs_rev_loader)

    class _BadConfReviewService:
        def get_approved_invoice_for_reconciliation(self, document_id, invoice_id, *, caller):
            return ApprovedInvoiceReview(
                review_id="REV-CONF-BAD",
                document_id=document_id,
                invoice_id=invoice_id,
                version=2,
                reviewer_id="EMP-010",
                effective_data={
                    "invoice_number": "INV-005",
                    "supplier_name": "Supplier 007",
                    "po_reference": "PO-005",
                    "total_amount": 9403.0,
                    "currency": "EGP",
                    "confidence_score": bad_conf,
                },
            )

    override = (
        InvoiceOverrideInput(
            po_id="PO-005",
            supplier_id="SUP-007",
            invoice_amount=9403.0,
            currency="EGP",
            needs_review=False,
            extracted_confidence=0.95,
            line_items=[InvoiceLineInput(sku="SKU-014", quantity=100, unit_price=94.03)],
        )
        if use_override
        else None
    )

    res = reconcile_supplier_invoice(
        ReconcileInvoiceInput(
            invoice_id="INV-005",
            caller_roles=["Finance Manager"],
            invoice_data=override,
        ),
        review_service=_BadConfReviewService(),
        caller=_finance_manager_caller(),
    )
    assert res.status == "needs_review"
    assert res.error_code == "INVALID_EFFECTIVE_DATA"
    assert res.data["review_status"] == "needs_review"
    assert any("confidence_score" in r for r in res.data["review_reasons"])


@pytest.mark.parametrize("use_override", [False, True])
def test_m2_effective_confidence_absent_preserves_existing_confidence(
    monkeypatch, use_override
):
    (
        real_loader,
        InvoiceLineInput,
        InvoiceOverrideInput,
        ReconcileInvoiceInput,
        invoice_tools,
        reconcile_supplier_invoice,
    ) = _reconcile_imports()
    from abdelrahman.milestone_4.document_review import ApprovedInvoiceReview

    def _needs_rev_loader(name: str):
        rows = [dict(r) for r in real_loader(name)]
        if use_override and name == "invoices":
            rows = [r for r in rows if r.get("invoice_id") != "INV-005"]
        elif name == "documents":
            for r in rows:
                if r.get("document_id") == "DOC-002":
                    r["needs_review"] = "True"
                    r["confidence"] = "0.70"
        return rows

    monkeypatch.setattr(invoice_tools, "load_dataset_records", _needs_rev_loader)

    class _NoConfReviewService:
        def get_approved_invoice_for_reconciliation(self, document_id, invoice_id, *, caller):
            return ApprovedInvoiceReview(
                review_id="REV-CONF-NONE",
                document_id=document_id,
                invoice_id=invoice_id,
                version=2,
                reviewer_id="EMP-010",
                effective_data={
                    "invoice_number": "INV-005",
                    "supplier_name": "Supplier 007",
                    "po_reference": "PO-005",
                    "total_amount": 9403.0,
                    "currency": "EGP",
                },
            )

    override = (
        InvoiceOverrideInput(
            po_id="PO-005",
            supplier_id="SUP-007",
            invoice_amount=9403.0,
            currency="EGP",
            extracted_confidence=0.88,
            line_items=[InvoiceLineInput(sku="SKU-014", quantity=100, unit_price=94.03)],
        )
        if use_override
        else None
    )

    res = reconcile_supplier_invoice(
        ReconcileInvoiceInput(
            invoice_id="INV-005",
            caller_roles=["Finance Manager"],
            invoice_data=override,
        ),
        review_service=_NoConfReviewService(),
        caller=_finance_manager_caller(),
    )
    assert res.status == "success"
    assert res.data["review_status"] == "pass"
    expected_conf = 0.88 if use_override else 0.93
    assert res.data["extracted_confidence"] == expected_conf


