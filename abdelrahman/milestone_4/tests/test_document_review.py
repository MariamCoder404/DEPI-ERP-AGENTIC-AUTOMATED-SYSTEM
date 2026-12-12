"""Tests for M4.3b.1 Document Review contracts & trusted extraction boundary."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from shared.hr_support.hr.core import CallerContext

from abdelrahman.milestone_1.schemas.m1_schemas import AuthContext, ExtractedDocumentData
from abdelrahman.milestone_4.document_review import (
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
    ReviewExtractionError,
)


class _StaticAuthProvider:
    def __init__(self, auth_ctx: AuthContext) -> None:
        self._auth_ctx = auth_ctx

    def authenticate(self, caller: CallerContext, auth_evidence=None) -> AuthContext:
        return self._auth_ctx


def test_valid_and_invalid_document_types():
    for doc_type in ("invoice", "purchase_order", "contract"):
        inp = CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type=doc_type)
        assert inp.expected_doc_type == doc_type

    with pytest.raises(ValidationError):
        CreateReviewInput(document_id="DOC-003", expected_doc_type="receipt")


def test_extra_caller_extraction_and_auth_fields_rejected():
    forbidden_extras = [
        {"extracted_data": {"total_amount": 100.0}},
        {"ToolStandardResponse": {"status": "success"}},
        {"auth_context": {"verified": True}},
        {"caller_roles": ["Finance Manager"]},
        {"verified": True},
        {"reviewer_id": "EMP-005"},
        {"status": "approved"},
        {"approved_for_downstream": True},
    ]
    for extra in forbidden_extras:
        with pytest.raises(ValidationError):
            CreateReviewInput(document_id="DOC-003", expected_doc_type="invoice", **extra)


def test_protected_and_unknown_correction_fields_rejected():
    for protected in sorted(PROTECTED_EXTRACTED_FIELDS):
        with pytest.raises(ValidationError, match="Protected field"):
            CorrectReviewInput(
                review_id="REV-001",
                expected_version=1,
                corrections={protected: "tampered"},
                reason="attempt protected edit",
            )

    with pytest.raises(ValidationError, match="Unknown correction field"):
        CorrectReviewInput(
            review_id="REV-001",
            expected_version=1,
            corrections={"nonexistent_field": "abc"},
            reason="unknown field",
        )


def test_editable_fields_validated_against_extracted_schema():
    valid = CorrectReviewInput(
        review_id="REV-001",
        expected_version=1,
        corrections={
            "invoice_number": "INV-009",
            "supplier_name": "Nile Tech",
            "total_amount": 1500.50,
            "currency": "EGP",
            "line_items": [{"description": "Item A", "quantity": 2, "unit_price": 750.25}],
        },
        reason="OCR misread total",
    )
    assert set(valid.corrections).issubset(EDITABLE_EXTRACTED_FIELDS)

    # Boolean rejected for numeric total_amount
    with pytest.raises(ValidationError):
        CorrectReviewInput(
            review_id="REV-001",
            expected_version=1,
            corrections={"total_amount": True},
            reason="bad type",
        )

    # Negative total_amount rejected by ExtractedDocumentData
    with pytest.raises(ValidationError):
        CorrectReviewInput(
            review_id="REV-001",
            expected_version=1,
            corrections={"total_amount": -10.0},
            reason="negative amount",
        )

    # Blank currency rejected
    with pytest.raises(ValidationError):
        CorrectReviewInput(
            review_id="REV-001",
            expected_version=1,
            corrections={"currency": "   "},
            reason="blank currency",
        )


def test_empty_corrections_and_blank_reasons_rejected():
    with pytest.raises(ValidationError):
        CorrectReviewInput(
            review_id="REV-001",
            expected_version=1,
            corrections={},
            reason="empty",
        )

    with pytest.raises(ValidationError):
        CorrectReviewInput(
            review_id="REV-001",
            expected_version=1,
            corrections={"supplier_name": "Valid"},
            reason="   ",
        )

    with pytest.raises(ValidationError):
        ResolveReviewInput(
            review_id="REV-001",
            expected_version=1,
            decision="approved",
            reason="   ",
        )


def test_get_and_list_review_input_validation():
    with pytest.raises(ValidationError):
        GetReviewInput()
    with pytest.raises(ValidationError):
        GetReviewInput(review_id="REV-001", document_id="DOC-003")
    with pytest.raises(ValidationError):
        GetReviewInput(related_id="INV-009")
    g = GetReviewInput(document_id="DOC-003")
    assert g.document_id == "DOC-003"

    l_inp = ListReviewsInput(status="pending_review", related_id="INV-009", limit=10)
    assert l_inp.limit == 10
    assert l_inp.related_id == "INV-009"
    with pytest.raises(ValidationError):
        ListReviewsInput(limit=500)


def test_public_constructor_rejects_arbitrary_extractor():
    with pytest.raises(TypeError):
        DocumentReviewService(extractor=lambda _req: None)  # type: ignore[call-arg]


def test_service_fails_closed_without_trusted_auth_or_extractor(monkeypatch):
    import abdelrahman.milestone_1.tools.document_tools as doc_tools_mod

    caller = CallerContext(user_id="EMP-010", role="manager", department_id="DPT-04")
    inp = CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice")

    # No TrustedAuthProvider -> fails closed
    svc_no_auth = DocumentReviewService()
    with pytest.raises(ReviewAuthorizationError) as exc_auth:
        svc_no_auth.run_trusted_extraction(inp, caller=caller)
    assert exc_auth.value.error_code == "UNVERIFIED_CALLER"

    # TrustedAuthProvider present, but trusted M1 extractor unavailable -> fails closed
    provider = _StaticAuthProvider(
        AuthContext(actor_id="EMP-010", roles=["Finance Manager"], verified=True, auth_source="test_jwt")
    )
    svc = DocumentReviewService(auth_provider=provider)
    monkeypatch.setattr(doc_tools_mod, "extract_document_data", None)
    with pytest.raises(ReviewExtractionError) as exc_ext:
        svc.run_trusted_extraction(inp, caller=caller)
    assert exc_ext.value.error_code == "EXTRACTOR_UNAVAILABLE"

    # CallerContext(role="manager", department_id="DPT-04") on an employee (EMP-001, DPT-01) cannot grant permissions
    emp_provider = _StaticAuthProvider(
        AuthContext(actor_id="EMP-001", roles=["employee"], verified=True, auth_source="test_jwt")
    )
    svc_emp = DocumentReviewService(auth_provider=emp_provider)
    forged_caller = CallerContext(user_id="EMP-001", role="manager", department_id="DPT-04")
    with pytest.raises(ReviewAuthorizationError) as exc_role:
        svc_emp.authorize_operation(forged_caller, "resolve")
    assert exc_role.value.error_code == "FORBIDDEN"


def test_mismatched_authenticated_identity_and_profile_rejected(monkeypatch):
    provider = _StaticAuthProvider(
        AuthContext(actor_id="EMP-010", roles=["Finance Manager"], verified=True, auth_source="test_jwt")
    )
    svc = DocumentReviewService(auth_provider=provider)
    caller = CallerContext(user_id="EMP-010", role="manager", department_id="DPT-04")

    # 1. Actor mismatch with CallerContext.user_id
    other_caller = CallerContext(user_id="EMP-001", role="manager", department_id="DPT-04")
    with pytest.raises(ReviewAuthorizationError) as exc_id:
        svc.authorize_operation(other_caller, "read")
    assert exc_id.value.error_code == "IDENTITY_MISMATCH"

    # 2. Profile employee_id mismatch with AuthContext.actor_id
    monkeypatch.setattr(
        "abdelrahman.milestone_4.document_review.lookup_employee_profile",
        lambda _aid: {
            "employee_id": "EMP-999",
            "department_id": "DPT-04",
            "department_domain": "finance",
            "role": "manager",
            "active": True,
        },
    )
    with pytest.raises(ReviewAuthorizationError) as exc_prof:
        svc.authorize_operation(caller, "read")
    assert exc_prof.value.error_code == "IDENTITY_MISMATCH"


def test_get_and_list_scope_isolation():
    # EMP-005 is HR manager (DPT-05): not authorized for 'invoice' or 'contract' (procurement/finance only)
    hr_provider = _StaticAuthProvider(
        AuthContext(actor_id="EMP-005", roles=["HR Manager"], verified=True, auth_source="test_jwt")
    )
    svc_hr = DocumentReviewService(auth_provider=hr_provider)
    hr_caller = CallerContext(user_id="EMP-005", role="manager", department_id="DPT-05")

    invoice_rec = DocumentReviewRecord(
        review_id="REV-INV",
        document_id="DOC-003",
        related_id="INV-009",
        document_type="invoice",
        status="pending_review",
        original_extracted={"confidence_score": 0.75},
        effective_data={"confidence_score": 0.75},
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )
    with pytest.raises(ReviewAuthorizationError) as exc_read:
        svc_hr.authorize_record_read(hr_caller, invoice_rec)
    assert exc_read.value.error_code == "FORBIDDEN"

    with pytest.raises(ReviewAuthorizationError) as exc_list:
        svc_hr.authorize_list_scope(hr_caller, ListReviewsInput(document_type="invoice"))
    assert exc_list.value.error_code == "FORBIDDEN"

    with pytest.raises(ReviewAuthorizationError) as exc_hr_list:
        svc_hr.authorize_list_scope(hr_caller, ListReviewsInput())
    assert exc_hr_list.value.error_code == "FORBIDDEN"

    # EMP-010 is Finance manager (DPT-04): authorized for invoice, purchase_order, contract
    fin_provider = _StaticAuthProvider(
        AuthContext(actor_id="EMP-010", roles=["Finance Manager"], verified=True, auth_source="test_jwt")
    )
    svc_fin = DocumentReviewService(auth_provider=fin_provider)
    fin_caller = CallerContext(user_id="EMP-010", role="manager", department_id="DPT-04")
    _, _, allowed_types = svc_fin.authorize_list_scope(fin_caller, ListReviewsInput())
    assert allowed_types == ("invoice", "purchase_order", "contract")

    # Ordinary verified employee cannot read or list review records
    emp_provider = _StaticAuthProvider(
        AuthContext(actor_id="EMP-001", roles=["employee"], verified=True, auth_source="test_jwt")
    )
    svc_emp = DocumentReviewService(auth_provider=emp_provider)
    emp_caller = CallerContext(user_id="EMP-001", role="employee", department_id="DPT-01")
    with pytest.raises(ReviewAuthorizationError) as exc_emp_read:
        svc_emp.authorize_record_read(emp_caller, invoice_rec)
    assert exc_emp_read.value.error_code == "FORBIDDEN"


def test_trusted_extraction_and_initial_revision_version_semantics():
    provider = _StaticAuthProvider(
        AuthContext(actor_id="EMP-010", roles=["Finance Manager"], verified=True, auth_source="test_jwt")
    )
    svc = DocumentReviewService(auth_provider=provider)
    caller = CallerContext(user_id="EMP-010", role="manager", department_id="DPT-04", correlation_id="corr-rev-1")
    inp = CreateReviewInput(document_id="DOC-003", related_id="INV-009", expected_doc_type="invoice")

    extracted, raw_resp, b_res = svc.run_trusted_extraction(inp, caller=caller)
    assert isinstance(extracted, ExtractedDocumentData)
    assert raw_resp.correlation_id == "corr-rev-1"
    assert b_res.auth_verified is True

    record, rev1 = svc.build_initial_review_draft(
        inp,
        review_id="REV-001",
        revision_id="REVN-001",
        extracted=extracted,
        bridge_resolution=b_res,
    )
    assert isinstance(record, DocumentReviewRecord)
    assert record.status == "pending_review"
    assert record.revision_count == 1
    assert record.version == 1
    assert record.approved_for_downstream is False
    assert record.reviewer_id is None
    assert record.reviewer_verified is False
    assert rev1.revision_number == 1
    assert rev1.action == "created"
    assert rev1.actor_id == "EMP-010"
    assert rev1.auth_verified is True
