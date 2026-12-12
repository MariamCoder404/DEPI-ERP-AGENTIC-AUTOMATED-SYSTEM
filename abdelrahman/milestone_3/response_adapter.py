"""
Lossless Response Adapter (Milestone 3)
=======================================
Converts M1/M2 ``ToolStandardResponse`` objects into ``StructuredResult``
while preserving status semantics, structured evidence, constraints,
approval flags, validation warnings, and correlation IDs.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from shared.agent_support.agents.contracts import Status, StructuredResult

from abdelrahman.milestone_1.schemas.m1_schemas import (
    CitationEvidence,
    ToolStandardResponse,
)

_STATUS_MAP: dict[str, Status] = {
    "success": "success",
    "pending_approval": "approval_required",
    "clarification_required": "needs_clarification",
    "blocked": "error",
    "needs_review": "partial",
}


def _format_evidence_citation(ev: CitationEvidence) -> str:
    """Format a CitationEvidence into a concise string resilient to check_output()."""
    return (
        f"{ev.document_id}:{ev.chunk_id} "
        f"({ev.document_title}) [score={ev.relevance_score:.2f}]"
    )


def map_tool_status(tool_status: str, error_code: str | None) -> Status:
    """Map ``ToolStandardResponse.status`` to ``StructuredResult.status``."""
    if tool_status == "failed":
        if error_code == "INSUFFICIENT_EVIDENCE":
            return "insufficient_evidence"
        return "error"
    return _STATUS_MAP.get(tool_status, "error")


def adapt_tool_response(
    tool_name: str,
    response: Any,
    request_correlation_id: str,
    agent_name: str = "knowledge_document",
    extra_warnings: list[str] | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> StructuredResult:
    """
    Convert a ``ToolStandardResponse`` (or dict) into ``StructuredResult``.

    Never raises on malformed tool responses; returns ``status="error"``
    with ``error_code="INVALID_TOOL_RESPONSE"`` instead.
    """
    try:
        tool_res = (
            response
            if isinstance(response, ToolStandardResponse)
            else ToolStandardResponse.model_validate(response)
        )
    except (ValidationError, TypeError, ValueError):
        return StructuredResult(
            agent=agent_name,
            status="error",
            message=f"Tool '{tool_name}' returned a malformed response.",
            error_code="INVALID_TOOL_RESPONSE",
            warnings=list(extra_warnings or []),
            correlation_id=request_correlation_id,
            metadata={
                "tool_name": tool_name,
                **(extra_metadata or {}),
            },
        )

    mapped_status = map_tool_status(tool_res.status, tool_res.error_code)
    warnings = list(extra_warnings or []) + list(tool_res.validation_messages)

    corr_mismatch = tool_res.correlation_id != request_correlation_id
    if corr_mismatch:
        warnings.append(
            f"Tool correlation_id '{tool_res.correlation_id}' differed from "
            f"request correlation_id '{request_correlation_id}'."
        )

    structured_evidence = [ev.model_dump(mode="json") for ev in tool_res.evidence]
    structured_constraints = [c.model_dump(mode="json") for c in tool_res.constraints]
    readable_evidence = [_format_evidence_citation(ev) for ev in tool_res.evidence]

    data_payload: dict[str, Any] = dict(tool_res.data or {})
    data_payload.setdefault("approval_required", tool_res.approval_required)
    data_payload.setdefault("evidence", structured_evidence)
    data_payload.setdefault("constraints", structured_constraints)
    data_payload["adapted_approval_required"] = tool_res.approval_required
    data_payload["adapted_evidence"] = structured_evidence
    data_payload["adapted_constraints"] = structured_constraints

    metadata: dict[str, Any] = {
        **(extra_metadata or {}),
        "tool_name": tool_name,
        "tool_status": tool_res.status,
        "approval_required": tool_res.approval_required,
        "tool_correlation_id": tool_res.correlation_id,
        "correlation_id_mismatch": corr_mismatch,
    }

    return StructuredResult(
        agent=agent_name,
        status=mapped_status,
        message=tool_res.summary,
        data=data_payload,
        error_code=tool_res.error_code,
        warnings=warnings,
        evidence=readable_evidence,
        correlation_id=request_correlation_id,
        metadata=metadata,
    )
