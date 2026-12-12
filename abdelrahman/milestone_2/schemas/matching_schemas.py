"""
Milestone 2 — Record Matching & Duplicate Detection Schemas
===========================================================
Defines Pydantic v2 input/output models for ``detect_duplicates`` and
``match_records``.

Owner: Abdelrahman Rizk
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from abdelrahman.milestone_1.schemas.m1_schemas import AuthContext


class DetectDuplicatesInput(BaseModel):
    """Input schema for ``detect_duplicates``."""

    model_config = ConfigDict(strict=True)

    dataset_name: str = Field(
        ...,
        min_length=1,
        description="Target CSV dataset name (e.g. 'leave_requests', 'invoices', 'suppliers').",
    )
    match_fields: list[str] = Field(
        ...,
        min_length=1,
        description="Column/field names to compare across records.",
    )
    normalize: bool = Field(
        True,
        description="If True, compare lowercase/whitespace-collapsed values.",
    )
    ignore_empty: bool = Field(
        True,
        description="If True, ignore rows where all match_fields are blank/None.",
    )
    records: Optional[list[dict[str, Any]]] = Field(
        None,
        description="Optional in-memory record list to scan instead of reading CSV.",
    )
    caller_roles: list[str] = Field(
        default_factory=lambda: ["system"],
        min_length=1,
        description="Caller-supplied RBAC roles (unverified unless auth_context is verified).",
    )
    auth_context: Optional[AuthContext] = Field(
        None,
        description="Optional verified authentication context.",
    )
    correlation_id: Optional[str] = Field(
        None, description="Optional caller-supplied correlation ID."
    )

    @model_validator(mode="after")
    def _validate_fields(self) -> "DetectDuplicatesInput":
        if not self.dataset_name.strip():
            raise ValueError("dataset_name must not be empty or whitespace-only.")
        if any(not isinstance(f, str) or not f.strip() for f in self.match_fields):
            raise ValueError("match_fields must contain non-empty strings.")
        return self


class DuplicateGroup(BaseModel):
    """A cluster of records identified as potential duplicates."""

    group_id: int
    match_key: dict[str, Any]
    records: list[dict[str, Any]]
    record_count: int
    match_type: Literal["exact", "normalized"]
    match_reason: str
    confidence: float = Field(..., ge=0.0, le=1.0)


class MatchRecordsInput(BaseModel):
    """Input schema for ``match_records``."""

    model_config = ConfigDict(strict=True)

    source_record: dict[str, Any] = Field(
        ..., description="Source record attributes to match against target dataset."
    )
    dataset_name: str = Field(
        ..., min_length=1, description="Target dataset name (e.g. 'suppliers', 'products')."
    )
    match_fields: list[str] = Field(
        ..., min_length=1, description="Fields used to match source against target records."
    )
    match_mode: Literal["exact", "normalized", "fuzzy"] = Field(
        "normalized",
        description="Matching strategy: 'exact', 'normalized', or 'fuzzy' (token Jaccard).",
    )
    max_results: int = Field(
        10, ge=1, le=100, description="Maximum number of candidate matches to return."
    )
    target_records: Optional[list[dict[str, Any]]] = Field(
        None,
        description="Optional in-memory candidate records instead of reading CSV.",
    )
    caller_roles: list[str] = Field(
        default_factory=lambda: ["system"],
        min_length=1,
        description="Caller-supplied RBAC roles (unverified unless auth_context is verified).",
    )
    auth_context: Optional[AuthContext] = Field(
        None,
        description="Optional verified authentication context.",
    )
    correlation_id: Optional[str] = Field(
        None, description="Optional caller-supplied correlation ID."
    )

    @model_validator(mode="after")
    def _validate_inputs(self) -> "MatchRecordsInput":
        if not self.dataset_name.strip():
            raise ValueError("dataset_name must not be empty or whitespace-only.")
        if any(not isinstance(f, str) or not f.strip() for f in self.match_fields):
            raise ValueError("match_fields must contain non-empty strings.")
        return self


class MatchResult(BaseModel):
    """A single candidate match with per-field scoring and ambiguity flag."""

    record: dict[str, Any]
    match_score: float = Field(..., ge=0.0, le=1.0)
    field_scores: dict[str, float] = Field(default_factory=dict)
    match_explanation: str
    matched_fields: list[str] = Field(default_factory=list)
    is_ambiguous: bool = False
