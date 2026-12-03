"""
M4.3a — Deterministic RAG Retrieval & Citation Evidence Engine
==============================================================
Provides RBAC-pre-filtered, deterministic BM25 retrieval over ``policies.csv``
and ``contracts.csv`` with verifiable ``CitationEvidence`` references,
structural citation-existence checking, and conflict indicators.

No LLM generation, vector database, or external API is used.
"""

from __future__ import annotations

import math
import re
import uuid
from collections import Counter
from typing import Any, Callable, Iterable, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from shared.hr_support.hr.core import CallerContext

from abdelrahman.milestone_1.schemas.m1_schemas import (
    CitationEvidence,
    ToolStandardResponse,
)
from abdelrahman.milestone_1.tools.policy_tools import (
    _STOPWORDS,
    _effective_read_roles_for_identity,
    _load_policy_index,
    _lookup_employee_profile,
)
from abdelrahman.milestone_1.utils.auth_helpers import resolve_identity_context
from abdelrahman.milestone_1.utils.dataset_loader import normalize_text
from abdelrahman.milestone_3.context_bridge import (
    FORBIDDEN_AUTH_OVERRIDE_KEYS,
    UNVERIFIED_CALLER_ROLE_PLACEHOLDER,
    BridgeResolution,
    ContextBridge,
    TrustedAuthProvider,
)

BM25_K1 = 1.5
BM25_B = 0.75

_CONFLICT_NUMBER_RE = re.compile(r"\b\d[\d,]*(?:\.\d+)?\b")
_POSITIVE_TERMS = frozenset({"allow", "allowed", "approved", "permit", "permitted"})
_NEGATIVE_TERMS = frozenset({"prohibit", "prohibited", "forbid", "forbidden", "blocked", "deny", "denied"})


class RagQueryInput(BaseModel):
    """
    Caller-facing input schema for ``rag_query``.

    Security: ``caller_roles``, ``auth_context``, ``verified``, and
    ``auth_source`` are intentionally excluded and rejected via ``extra='forbid'``.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="Natural-language retrieval query (1-1000 chars).",
    )
    domain: Optional[str] = Field(
        None,
        min_length=1,
        description="Optional domain filter (e.g. 'hr', 'finance', 'procurement').",
    )
    top_k: int = Field(
        5,
        ge=1,
        le=20,
        description="Maximum number of chunks to return (1-20).",
    )
    min_score: float = Field(
        0.1,
        ge=0.0,
        le=1.0,
        allow_inf_nan=False,
        description="Minimum normalized BM25 score threshold [0.0, 1.0].",
    )

    @model_validator(mode="after")
    def _validate_strings(self) -> "RagQueryInput":
        if not self.query.strip():
            raise ValueError("query must not be empty or whitespace-only.")
        if self.domain is not None and not self.domain.strip():
            raise ValueError("domain must not be empty or whitespace-only when provided.")
        return self


class RagChunkMetadata(BaseModel):
    """Source provenance and BM25 scoring metadata for a retrieved chunk."""

    document_id: str
    chunk_id: str
    source_table: Literal["policies.csv", "contracts.csv"]
    page_number: int = 1
    section: str = "row"
    raw_scope: str
    domains: list[str]
    bm25_score: float
    normalized_score: float = Field(..., ge=0.0, le=1.0)


class RagQueryOutput(BaseModel):
    """Typed payload embedded in ``ToolStandardResponse.data`` for ``rag_query``."""

    query: str
    corpus: list[str] = Field(default_factory=lambda: ["policies.csv", "contracts.csv"])
    matched_count: int
    chunks: list[RagChunkMetadata] = Field(default_factory=list)
    conflicting_sources: bool = False
    conflict_notes: list[str] = Field(default_factory=list)
    citation_ids_verified: bool = Field(
        ...,
        description=(
            "Structural existence check only: True when every returned citation's "
            "chunk_id and document_id exist in the RBAC-filtered eligible corpus. "
            "Does NOT claim semantic support for a generated answer."
        ),
    )
    auth_verified: bool
    auth_state: str


def _tokenize_ordered(text: str) -> list[str]:
    """Deterministic lowercase word tokenizer preserving term frequency."""
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _normalize_bm25(raw_score: float) -> float:
    """
    Monotonic bounded normalization: ``raw_score / (raw_score + 1.0)``.

    Maps ``[0, inf)`` into ``[0.0, 1.0)`` while preserving absolute score
    weakness (unlike min-max normalization, a weak 1-term match does not
    artificially become 1.0) and preserving exact BM25 rank order.
    """
    if raw_score <= 0.0:
        return 0.0
    return round(raw_score / (raw_score + 1.0), 4)


def _detect_conflicts(returned_chunks: list[dict[str, Any]]) -> tuple[bool, list[str]]:
    """
    Detect structural/numeric/polarity conflicts among RBAC-filtered results.

    Only inspects chunks already authorized for the caller.
    """
    if len(returned_chunks) < 2:
        return False, []

    notes: list[str] = []
    by_domain: dict[str, list[dict[str, Any]]] = {}
    for ch in returned_chunks:
        for dom in ch["domains"]:
            by_domain.setdefault(dom, []).append(ch)

    for dom, items in sorted(by_domain.items()):
        if len(items) < 2:
            continue
        # Check differing numeric thresholds across different documents in same domain
        doc_nums: dict[str, set[str]] = {}
        has_pos = False
        has_neg = False
        for item in items:
            txt = item["citation"].citation_text
            nums = set(_CONFLICT_NUMBER_RE.findall(txt))
            if nums:
                doc_nums[item["id"]] = nums
            toks = set(_tokenize_ordered(txt))
            if toks & _POSITIVE_TERMS:
                has_pos = True
            if toks & _NEGATIVE_TERMS:
                has_neg = True
        if len(doc_nums) >= 2:
            distinct_sets = {frozenset(v) for v in doc_nums.values()}
            if len(distinct_sets) > 1:
                notes.append(
                    f"Domain '{dom}' contains multiple sources with differing numeric values "
                    f"({', '.join(sorted(doc_nums))})."
                )
        if has_pos and has_neg:
            notes.append(
                f"Domain '{dom}' contains both permissive and restrictive policy clauses."
            )

    deduped = list(dict.fromkeys(notes))
    return bool(deduped), deduped


class RagRetrievalService:
    """
    Deterministic RBAC-filtered BM25 retrieval service over ``policies.csv``
    and ``contracts.csv``.
    """

    def __init__(
        self,
        *,
        auth_provider: Optional[TrustedAuthProvider] = None,
        index_loader: Optional[Callable[[], Iterable[dict[str, Any]]]] = None,
    ) -> None:
        self._bridge = ContextBridge(auth_provider=auth_provider)
        self._index_loader = index_loader or _load_policy_index

    def _build_safe_chunks(self) -> list[dict[str, Any]]:
        """Load deterministic chunks, skipping any malformed entries safely."""
        safe: list[dict[str, Any]] = []
        raw_items = self._index_loader() or ()
        for idx, item in enumerate(raw_items):
            if not isinstance(item, dict):
                continue
            cit = item.get("citation")
            if not isinstance(cit, CitationEvidence):
                continue
            doc_id = str(item.get("id") or cit.document_id or "").strip()
            chunk_id = str(cit.chunk_id or f"{doc_id}-C{idx + 1:02d}").strip()
            text = (cit.citation_text or "").strip()
            if not doc_id or not chunk_id or not text:
                continue

            source = item.get("source", "policies.csv")
            source_table: Literal["policies.csv", "contracts.csv"] = (
                "contracts.csv" if source == "contracts.csv" else "policies.csv"
            )
            # CSV rows have no native page structure: explicitly set page_number=1, section="row".
            safe_cit = cit.model_copy(
                update={
                    "document_id": doc_id,
                    "chunk_id": chunk_id,
                    "page_number": 1,
                    "citation_text": text,
                }
            )
            raw_tokens = _tokenize_ordered(f"{doc_id} {safe_cit.document_title} {text}")
            filtered_tokens = [t for t in raw_tokens if t not in _STOPWORDS]
            tokens = filtered_tokens if filtered_tokens else raw_tokens
            if not tokens:
                continue

            safe.append(
                {
                    "id": doc_id,
                    "chunk_id": chunk_id,
                    "source": source_table,
                    "page_number": 1,
                    "section": "row",
                    "raw_scope": normalize_text(str(item.get("raw_scope", ""))),
                    "domains": sorted(
                        {normalize_text(d) for d in item.get("domains", ()) if normalize_text(d)}
                    ),
                    "access_roles": {
                        normalize_text(r) for r in item.get("access_roles", ()) if normalize_text(r)
                    },
                    "citation": safe_cit,
                    "tokens": tokens,
                    "tf": Counter(tokens),
                }
            )
        return safe

    def query(
        self,
        params: RagQueryInput | dict[str, Any],
        *,
        caller: Optional[CallerContext] = None,
        bridge_resolution: Optional[BridgeResolution] = None,
        correlation_id: Optional[str] = None,
    ) -> ToolStandardResponse:
        """Execute RBAC-pre-filtered BM25 retrieval and return verifiable citations."""
        corr = (
            correlation_id
            or (bridge_resolution.correlation_id if bridge_resolution else None)
            or (caller.correlation_id if caller else None)
            or str(uuid.uuid4())
        )

        # Reject caller-supplied auth override keys in raw dict inputs
        if isinstance(params, dict):
            forbidden = sorted(k for k in FORBIDDEN_AUTH_OVERRIDE_KEYS if k in params)
            if forbidden:
                return ToolStandardResponse(
                    status="blocked",
                    summary=(
                        "FORBIDDEN_AUTH_OVERRIDE: Caller-supplied authentication overrides "
                        f"are forbidden: {', '.join(forbidden)}."
                    ),
                    data={"error_code": "FORBIDDEN_AUTH_OVERRIDE"},
                    validation_messages=[f"Rejected forbidden auth keys: {', '.join(forbidden)}."],
                    evidence=[],
                    constraints=[],
                    approval_required=False,
                    error_code="FORBIDDEN_AUTH_OVERRIDE",
                    correlation_id=corr,
                )
            try:
                validated = RagQueryInput(**params)
            except ValidationError as exc:
                return ToolStandardResponse(
                    status="failed",
                    summary=f"VALIDATION_ERROR: Invalid rag_query input ({exc.errors()[0]['msg']}).",
                    data={"error_code": "VALIDATION_ERROR"},
                    validation_messages=[str(exc)],
                    evidence=[],
                    constraints=[],
                    approval_required=False,
                    error_code="VALIDATION_ERROR",
                    correlation_id=corr,
                )
        elif isinstance(params, RagQueryInput):
            validated = params
        else:
            return ToolStandardResponse(
                status="failed",
                summary="VALIDATION_ERROR: params must be RagQueryInput or dict.",
                data={"error_code": "VALIDATION_ERROR"},
                evidence=[],
                constraints=[],
                approval_required=False,
                error_code="VALIDATION_ERROR",
                correlation_id=corr,
            )

        # Resolve identity via ContextBridge (never trusting CallerContext.role)
        if bridge_resolution is not None:
            b_res = bridge_resolution
        elif caller is not None:
            b_res = self._bridge.resolve(caller)
        else:
            b_res = BridgeResolution(
                allowed=True,
                auth_verified=False,
                auth_context=None,
                trusted_roles=[],
                tool_caller_roles=[UNVERIFIED_CALLER_ROLE_PLACEHOLDER],
                actor_id=None,
                correlation_id=corr,
            )

        if not b_res.allowed:
            err_code = b_res.error_code or "UNVERIFIED_CALLER"
            return ToolStandardResponse(
                status="blocked",
                summary=b_res.reason or f"{err_code}: Caller identity could not be verified.",
                data={"error_code": err_code, "auth_verified": False},
                validation_messages=list(b_res.warnings),
                evidence=[],
                constraints=[],
                approval_required=False,
                error_code=err_code,
                correlation_id=corr,
            )

        auth_res = resolve_identity_context(
            b_res.tool_caller_roles,
            b_res.auth_context,
            allow_unverified_fallback=True,
        )
        if not auth_res.allowed:
            err_code = auth_res.error_code or "UNVERIFIED_AUTH_CONTEXT"
            return ToolStandardResponse(
                status="blocked",
                summary=f"{err_code}: Caller identity could not be verified.",
                data={
                    "error_code": err_code,
                    "auth_verified": auth_res.auth_verified,
                    "auth_state": auth_res.auth_state,
                },
                validation_messages=list(auth_res.warnings),
                evidence=[],
                constraints=[],
                approval_required=False,
                error_code=err_code,
                correlation_id=corr,
            )

        actor_profile = (
            _lookup_employee_profile(auth_res.actor_id)
            if auth_res.auth_verified
            else None
        )
        read_roles, public_all_only, role_notes = _effective_read_roles_for_identity(
            auth_res, actor_profile
        )

        # RBAC pre-filtering BEFORE scoring, counting, or conflict detection
        all_chunks = self._build_safe_chunks()
        requested_domain = normalize_text(validated.domain) if validated.domain else None

        eligible_chunks = [
            ch
            for ch in all_chunks
            if (not public_all_only or ch["raw_scope"] == "all")
            and bool(read_roles & ch["access_roles"])
            and (requested_domain is None or requested_domain in ch["domains"])
        ]

        raw_q_tokens = _tokenize_ordered(validated.query)
        q_tokens = [t for t in raw_q_tokens if t not in _STOPWORDS] or raw_q_tokens

        scored_entries: list[tuple[float, int, str, float, dict[str, Any]]] = []
        if eligible_chunks and q_tokens:
            n_docs = len(eligible_chunks)
            avgdl = sum(len(ch["tokens"]) for ch in eligible_chunks) / n_docs
            unique_q_terms = list(dict.fromkeys(q_tokens))
            df_map = {
                term: sum(1 for ch in eligible_chunks if term in ch["tf"])
                for term in unique_q_terms
            }
            idf_map = {
                term: math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
                for term, df in df_map.items()
            }

            for ch in eligible_chunks:
                dl = len(ch["tokens"])
                bm25_raw = 0.0
                for term in q_tokens:
                    tf = ch["tf"].get(term, 0)
                    if tf <= 0:
                        continue
                    idf = idf_map[term]
                    denom = tf + BM25_K1 * (1.0 - BM25_B + BM25_B * (dl / avgdl))
                    bm25_raw += idf * ((tf * (BM25_K1 + 1.0)) / denom)

                norm_score = _normalize_bm25(bm25_raw)
                if norm_score >= validated.min_score and bm25_raw > 0.0:
                    source_priority = 1 if ch["source"] == "policies.csv" else 0
                    scored_entries.append(
                        (bm25_raw, source_priority, ch["chunk_id"], norm_score, ch)
                    )

        # Deterministic tie-breaking: (-bm25_score, -source_priority, chunk_id)
        scored_entries.sort(key=lambda item: (-item[0], -item[1], item[2]))
        top_entries = scored_entries[: validated.top_k]

        validation_messages = list(b_res.warnings) + list(auth_res.warnings) + role_notes

        if not top_entries:
            out_empty = RagQueryOutput(
                query=validated.query,
                matched_count=0,
                chunks=[],
                conflicting_sources=False,
                conflict_notes=[],
                citation_ids_verified=True,
                auth_verified=auth_res.auth_verified,
                auth_state=auth_res.auth_state,
            )
            payload = out_empty.model_dump(mode="json")
            payload["error_code"] = "INSUFFICIENT_EVIDENCE"
            return ToolStandardResponse(
                status="failed",
                summary=(
                    "INSUFFICIENT_EVIDENCE: No authorized policy or contract chunks "
                    f"met min_score={validated.min_score:.2f} for query '{validated.query}'."
                ),
                data=payload,
                validation_messages=validation_messages,
                evidence=[],
                constraints=[],
                approval_required=False,
                error_code="INSUFFICIENT_EVIDENCE",
                correlation_id=corr,
            )

        eligible_lookup = {ch["chunk_id"]: ch["id"] for ch in eligible_chunks}
        returned_citations: list[CitationEvidence] = []
        chunk_meta_list: list[RagChunkMetadata] = []
        returned_chunks_raw: list[dict[str, Any]] = []

        for bm25_raw, _, chunk_id, norm_score, ch in top_entries:
            cit = ch["citation"].model_copy(update={"relevance_score": norm_score})
            returned_citations.append(cit)
            returned_chunks_raw.append(ch)
            chunk_meta_list.append(
                RagChunkMetadata(
                    document_id=ch["id"],
                    chunk_id=chunk_id,
                    source_table=ch["source"],
                    page_number=ch["page_number"],
                    section=ch["section"],
                    raw_scope=ch["raw_scope"],
                    domains=ch["domains"],
                    bm25_score=round(bm25_raw, 4),
                    normalized_score=norm_score,
                )
            )

        # Structural existence check only (does NOT claim semantic verification)
        citation_ids_verified = all(
            eligible_lookup.get(c.chunk_id) == c.document_id
            for c in returned_citations
        )
        conflicting_sources, conflict_notes = _detect_conflicts(returned_chunks_raw)

        out = RagQueryOutput(
            query=validated.query,
            matched_count=len(returned_citations),
            chunks=chunk_meta_list,
            conflicting_sources=conflicting_sources,
            conflict_notes=conflict_notes,
            citation_ids_verified=citation_ids_verified,
            auth_verified=auth_res.auth_verified,
            auth_state=auth_res.auth_state,
        )
        return ToolStandardResponse(
            status="success",
            summary=f"Retrieved {len(returned_citations)} authorized citation chunk(s).",
            data=out.model_dump(mode="json"),
            validation_messages=validation_messages,
            evidence=returned_citations,
            constraints=[],
            approval_required=False,
            correlation_id=corr,
        )
