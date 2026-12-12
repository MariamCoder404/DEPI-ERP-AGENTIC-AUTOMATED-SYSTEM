"""Tests for Milestone 3 lossless ToolStandardResponse -> StructuredResult adapter."""

from __future__ import annotations

import pytest

from abdelrahman.milestone_1.schemas.m1_schemas import (
    CitationEvidence,
    ConstraintEvaluation,
    ToolStandardResponse,
)
from abdelrahman.milestone_3.response_adapter import adapt_tool_response


@pytest.mark.parametrize(
    "tool_status,error_code,expected_status",
    [
        ("success", None, "success"),
        ("pending_approval", None, "approval_required"),
        ("clarification_required", None, "needs_clarification"),
        ("blocked", "FORBIDDEN", "error"),
        ("needs_review", None, "partial"),
        ("failed", "INSUFFICIENT_EVIDENCE", "insufficient_evidence"),
        ("failed", "NOT_FOUND", "error"),
    ],
)
def test_status_mappings(tool_status, error_code, expected_status):
    resp = ToolStandardResponse(
        status=tool_status,
        summary="summary",
        approval_required=(tool_status in {"pending_approval", "needs_review"}),
        error_code=error_code,
        correlation_id="corr-1",
    )
    adapted = adapt_tool_response("retrieve_policy", resp, "corr-1")
    assert adapted.status == expected_status
    assert adapted.metadata["tool_status"] == tool_status
    assert adapted.metadata["tool_name"] == "retrieve_policy"


def test_needs_review_is_never_mapped_to_approval_required():
    resp = ToolStandardResponse(
        status="needs_review",
        summary="Low confidence",
        approval_required=True,
        correlation_id="corr-2",
    )
    adapted = adapt_tool_response("extract_document_data", resp, "corr-2")
    assert adapted.status == "partial"
    assert adapted.metadata["tool_status"] == "needs_review"
    assert adapted.metadata["approval_required"] is True
    assert adapted.data["approval_required"] is True


def test_preserves_structured_evidence_constraints_and_warnings():
    ev = CitationEvidence(
        document_id="POL-001",
        document_title="Procurement Policy",
        chunk_id="POL-001-C1",
        page_number=1,
        citation_text="Orders above 50,000 EGP require manager approval.",
        relevance_score=0.95,
    )
    con = ConstraintEvaluation(
        rule_id="POL-001",
        rule_name="Spending Threshold",
        passed=False,
        details="Amount exceeds threshold.",
        required_role="Procurement Manager",
    )
    resp = ToolStandardResponse(
        status="pending_approval",
        summary="Approval required.",
        data={"amount": 60000},
        validation_messages=["Threshold exceeded"],
        evidence=[ev],
        constraints=[con],
        approval_required=True,
        correlation_id="corr-3",
    )
    adapted = adapt_tool_response("validate_policy_compliance", resp, "corr-3")
    assert adapted.status == "approval_required"
    assert adapted.warnings == ["Threshold exceeded"]
    assert len(adapted.evidence) == 1
    assert "POL-001:POL-001-C1" in adapted.evidence[0]
    assert adapted.data["evidence"][0]["citation_text"] == ev.citation_text
    assert adapted.data["constraints"][0]["rule_id"] == "POL-001"
    assert adapted.data["amount"] == 60000


def test_correlation_id_mismatch_is_explicitly_recorded():
    resp = ToolStandardResponse(
        status="success",
        summary="ok",
        correlation_id="corr-tool-999",
    )
    adapted = adapt_tool_response("retrieve_policy", resp, "corr-req-111")
    assert adapted.correlation_id == "corr-req-111"
    assert adapted.metadata["tool_correlation_id"] == "corr-tool-999"
    assert adapted.metadata["correlation_id_mismatch"] is True
    assert any("corr-tool-999" in w for w in adapted.warnings)


def test_malformed_tool_response_handled_safely():
    adapted = adapt_tool_response("retrieve_policy", {"bad": "shape"}, "corr-bad")
    assert adapted.status == "error"
    assert adapted.error_code == "INVALID_TOOL_RESPONSE"
    assert adapted.correlation_id == "corr-bad"


def test_preserves_preexisting_data_evidence_and_constraints_without_overwrite():
    ev = CitationEvidence(
        document_id="POL-001",
        document_title="Procurement Policy",
        chunk_id="POL-001-C1",
        page_number=1,
        citation_text="Policy text.",
        relevance_score=0.9,
    )
    con = ConstraintEvaluation(
        rule_id="POL-001",
        rule_name="Threshold",
        passed=True,
        details="Passed.",
    )
    resp = ToolStandardResponse(
        status="success",
        summary="ok",
        data={
            "evidence": ["preexisting-tool-evidence"],
            "constraints": {"preexisting": True},
        },
        evidence=[ev],
        constraints=[con],
        correlation_id="corr-collision",
    )
    adapted = adapt_tool_response("retrieve_policy", resp, "corr-collision")
    assert adapted.data["evidence"] == ["preexisting-tool-evidence"]
    assert adapted.data["constraints"] == {"preexisting": True}
    assert adapted.data["adapted_evidence"][0]["document_id"] == "POL-001"
    assert adapted.data["adapted_constraints"][0]["rule_id"] == "POL-001"
