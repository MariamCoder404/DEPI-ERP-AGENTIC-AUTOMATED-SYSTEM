"""
Milestone 2 — Duplicate Detection & Record Matching Tools
=========================================================
Implements:
    - ``detect_duplicates``: non-destructive exact and normalized duplicate
      cluster detection across any approved SmartERP dataset or caller record list.
    - ``match_records``: configurable exact, normalized, and token-Jaccard
      record matching with explicit explanations and ambiguity preservation.

Neither tool deletes, mutates, or forces uncertain matches.

Owner: Abdelrahman Rizk
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from typing import Any, Optional

from abdelrahman.milestone_1.schemas.m1_schemas import (
    CitationEvidence,
    ToolStandardResponse,
)
from abdelrahman.milestone_1.utils.audit_logger import log_tool_execution
from abdelrahman.milestone_1.utils.auth_helpers import (
    AuthResolution,
    lookup_employee_profile,
    resolve_identity_context,
)
from abdelrahman.milestone_1.utils.dataset_loader import (
    DatasetFormatError,
    DatasetLoadError,
    DatasetNotFoundError,
    DatasetSchemaError,
    get_dataset_columns,
    load_dataset_records,
    normalize_text,
    tokenize_text,
)
from abdelrahman.milestone_2.schemas.matching_schemas import (
    DetectDuplicatesInput,
    DuplicateGroup,
    MatchRecordsInput,
    MatchResult,
)


_RESTRICTED_DATASET_ALLOWED_ROLES: dict[str, set[str]] = {
    "payroll": {"hr", "hr manager", "finance", "finance manager", "cfo"},
    "employees": {"hr", "hr manager", "finance manager", "cfo"},
    "leave_balances": {"hr", "hr manager", "finance manager", "cfo"},
    "budgets": {"finance", "finance manager", "accounts payable", "cfo"},
    "payments": {"finance", "finance manager", "accounts payable", "cfo"},
    "contracts": {
        "procurement",
        "procurement officer",
        "procurement manager",
        "finance",
        "finance manager",
        "cfo",
    },
    "policies": {
        "hr",
        "hr manager",
        "procurement",
        "procurement manager",
        "finance",
        "finance manager",
        "cfo",
    },
    "audit_events": {
        "finance manager",
        "cfo",
        "hr manager",
        "procurement manager",
    },
}

_SCOPED_DOMAIN_ROLES: dict[str, str] = {
    "hr": "hr",
    "hr manager": "hr",
    "finance": "finance",
    "finance manager": "finance",
    "accounts payable": "finance",
    "cfo": "finance",
    "procurement": "procurement",
    "procurement officer": "procurement",
    "procurement manager": "procurement",
}


def _authorize_m2_dataset_access(
    caller_roles: list[str],
    auth_context: Any,
    dataset_name: str,
) -> tuple[AuthResolution, bool, Optional[str], list[str]]:
    """
    Resolve caller identity for Milestone 2 tools and enforce verified RBAC on
    restricted datasets.

    Unverified ``caller_roles`` (even under ``SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES``)
    never grant access to restricted datasets (e.g. ``payroll``, ``employees``,
    ``budgets``, ``payments``, ``audit_events``).
    """
    dataset_key = normalize_text(dataset_name)
    allowed_roles = _RESTRICTED_DATASET_ALLOWED_ROLES.get(dataset_key)
    is_restricted = allowed_roles is not None

    auth_res = resolve_identity_context(
        caller_roles,
        auth_context,
        allow_unverified_fallback=not is_restricted,
    )
    if not auth_res.allowed:
        err = auth_res.error_code or "UNVERIFIED_AUTH_CONTEXT"
        return auth_res, False, err, list(auth_res.warnings)

    actor_profile = (
        lookup_employee_profile(auth_res.actor_id)
        if auth_res.auth_verified
        else None
    )
    if actor_profile is not None and not actor_profile["active"]:
        return (
            auth_res,
            False,
            "INACTIVE_ACTOR",
            list(auth_res.warnings)
            + [
                f"Authenticated actor '{auth_res.actor_id}' is marked inactive in employees.csv."
            ],
        )

    if not is_restricted:
        return auth_res, True, None, list(auth_res.warnings)

    if not auth_res.auth_verified or auth_res.auth_state != "verified":
        return (
            auth_res,
            False,
            "MISSING_AUTH_CONTEXT",
            list(auth_res.warnings)
            + [f"Access to restricted dataset '{dataset_name}' requires verified AuthContext."],
        )

    if actor_profile is None:
        return (
            auth_res,
            False,
            "FORBIDDEN",
            list(auth_res.warnings)
            + [
                f"Restricted dataset '{dataset_name}' requires an active attributed actor in employees.csv "
                "(no separate admin/service registry exists)."
            ],
        )

    expanded_trusted: set[str] = set()
    actor_domain = actor_profile["department_domain"]
    for raw_role in auth_res.trusted_roles:
        role_norm = normalize_text(raw_role)
        if not role_norm:
            continue
        if role_norm in {"manager", "approver"}:
            if actor_profile["role"] in {"manager", "approver"} and actor_domain:
                expanded_trusted.add(actor_domain)
        elif role_norm in _SCOPED_DOMAIN_ROLES:
            if actor_domain == _SCOPED_DOMAIN_ROLES[role_norm]:
                expanded_trusted.add(role_norm)
        else:
            expanded_trusted.add(role_norm)

    if not (expanded_trusted & allowed_roles):
        return (
            auth_res,
            False,
            "FORBIDDEN",
            list(auth_res.warnings)
            + [
                f"FORBIDDEN: Verified actor '{auth_res.actor_id}' ({actor_domain or 'unscoped'}) "
                f"lacks permission for restricted dataset '{dataset_name}'."
            ],
        )

    return auth_res, True, None, list(auth_res.warnings)


def _load_target_data(
    dataset_name: str,
    override_records: Optional[list[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return records and available field names from either CSV or override list."""
    if override_records is not None:
        cols: list[str] = []
        seen: set[str] = set()
        for rec in override_records:
            for k in rec.keys():
                if k not in seen:
                    seen.add(k)
                    cols.append(k)
        return [dict(r) for r in override_records], cols
    return load_dataset_records(dataset_name), get_dataset_columns(dataset_name)


def _dataset_load_error_code(exc: DatasetLoadError) -> str:
    """Map known loader failures without classifying unexpected errors as missing data."""
    if isinstance(exc, DatasetSchemaError):
        return "DATASET_SCHEMA_ERROR"
    if isinstance(exc, DatasetFormatError):
        return "DATASET_FORMAT_ERROR"
    if isinstance(exc, DatasetNotFoundError):
        return "DATASET_NOT_FOUND"
    raise exc


def _raw_str(value: Any) -> str:
    return "" if value is None else str(value)


def _record_identifier(record: dict[str, Any], index: int) -> str:
    for key in (
        "invoice_id",
        "po_id",
        "supplier_id",
        "employee_id",
        "leave_request_id",
        "document_id",
        "payment_id",
        "sku",
        "contract_id",
        "policy_id",
        "receipt_id",
        "id",
    ):
        val = record.get(key)
        if val not in (None, ""):
            return str(val)
    return f"row-{index}"


# =====================================================================
#  detect_duplicates
# =====================================================================


def detect_duplicates(params: DetectDuplicatesInput) -> ToolStandardResponse:
    """
    Scan a dataset (or supplied record list) for potential duplicate records
    on configurable ``match_fields`` without modifying or deleting any data.
    """
    correlation_id = params.correlation_id or str(uuid.uuid4())
    auth_res, access_allowed, auth_err_code, auth_warnings = _authorize_m2_dataset_access(
        params.caller_roles, params.auth_context, params.dataset_name
    )
    effective_roles = auth_res.effective_roles if access_allowed else params.caller_roles
    actor_id = auth_res.actor_id
    auth_verified = auth_res.auth_verified

    if not access_allowed:
        err_code = auth_err_code or "UNVERIFIED_AUTH_CONTEXT"
        summary = (
            auth_warnings[-1]
            if auth_warnings
            else f"{err_code}: Caller is not authorized to inspect '{params.dataset_name}'."
        )
        response = ToolStandardResponse(
            status="blocked",
            summary=summary,
            data={
                "error_code": err_code,
                "dataset_name": params.dataset_name,
                "auth_verified": auth_verified,
                "auth_state": auth_res.auth_state,
            },
            validation_messages=auth_warnings,
            evidence=[],
            constraints=[],
            approval_required=False,
            error_code=err_code,
            correlation_id=correlation_id,
        )
        log_tool_execution(
            correlation_id=correlation_id,
            tool_name="detect_duplicates",
            caller_roles=params.caller_roles,
            actor_id=actor_id,
            auth_verified=auth_verified,
            status=response.status,
            error_code=response.error_code,
            summary=response.summary,
            inputs=params.model_dump(mode="json"),
            outputs=response.model_dump(mode="json"),
            audit_metadata={
                "dataset_name": params.dataset_name,
                "auth_verified": auth_verified,
                "auth_state": auth_res.auth_state,
            },
        )
        return response

    try:
        records, columns = _load_target_data(params.dataset_name, params.records)
    except DatasetLoadError as exc:
        error_code = _dataset_load_error_code(exc)
        response = ToolStandardResponse(
            status="failed",
            summary=f"{error_code}: {exc}",
            data={"error_code": error_code, "dataset_name": params.dataset_name},
            validation_messages=auth_warnings + [str(exc)],
            evidence=[],
            constraints=[],
            approval_required=False,
            error_code=error_code,
            correlation_id=correlation_id,
        )
        log_tool_execution(
            correlation_id=correlation_id,
            tool_name="detect_duplicates",
            caller_roles=effective_roles,
            actor_id=actor_id,
            auth_verified=auth_verified,
            status=response.status,
            error_code=response.error_code,
            summary=response.summary,
            inputs=params.model_dump(mode="json"),
            outputs=response.model_dump(mode="json"),
        )
        return response

    match_fields = [f.strip() for f in params.match_fields]
    missing_cols = [f for f in match_fields if f not in columns]
    if missing_cols:
        msg = (
            f"Field(s) {missing_cols} not found in '{params.dataset_name}'. "
            f"Available columns: {columns}."
        )
        response = ToolStandardResponse(
            status="failed",
            summary=f"INVALID_MATCH_FIELDS: {msg}",
            data={"error_code": "INVALID_MATCH_FIELDS", "missing_fields": missing_cols},
            validation_messages=auth_warnings + [msg],
            evidence=[],
            constraints=[],
            approval_required=False,
            error_code="INVALID_MATCH_FIELDS",
            correlation_id=correlation_id,
        )
        log_tool_execution(
            correlation_id=correlation_id,
            tool_name="detect_duplicates",
            caller_roles=effective_roles,
            actor_id=actor_id,
            auth_verified=auth_verified,
            status=response.status,
            error_code=response.error_code,
            summary=response.summary,
            inputs=params.model_dump(mode="json"),
            outputs=response.model_dump(mode="json"),
        )
        return response

    buckets: dict[tuple[str, ...], list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    skipped_empty = 0

    for idx, rec in enumerate(records):
        key_parts = tuple(
            normalize_text(rec.get(field)) if params.normalize else _raw_str(rec.get(field))
            for field in match_fields
        )
        if params.ignore_empty and all(part == "" for part in key_parts):
            skipped_empty += 1
            continue
        buckets[key_parts].append((idx, rec))

    groups: list[DuplicateGroup] = []
    evidence: list[CitationEvidence] = []
    group_counter = 0

    for key_parts, bucket in buckets.items():
        if len(bucket) < 2:
            continue
        group_counter += 1
        bucket_records = [rec for _, rec in bucket]
        raw_tuples = {
            tuple(_raw_str(rec.get(f)) for f in match_fields) for rec in bucket_records
        }
        is_exact = len(raw_tuples) == 1
        match_type = "exact" if is_exact else "normalized"
        # Deterministic match-strength indicator (1.0 exact verbatim, 0.9 normalized equivalence)
        confidence = 1.0 if is_exact else 0.9

        match_key = dict(zip(match_fields, key_parts))
        key_desc = ", ".join(f"{f}={match_key[f]!r}" for f in match_fields)
        ids = [_record_identifier(rec, idx) for idx, rec in bucket]
        reason = (
            f"{len(bucket_records)} records share identical raw values for [{key_desc}]"
            if is_exact
            else f"{len(bucket_records)} records match after whitespace/case normalization for [{key_desc}]"
        )

        groups.append(
            DuplicateGroup(
                group_id=group_counter,
                match_key=match_key,
                records=bucket_records,
                record_count=len(bucket_records),
                match_type=match_type,
                match_reason=reason,
                confidence=confidence,
            )
        )
        evidence.append(
            CitationEvidence(
                document_id=params.dataset_name,
                document_title=f"Dataset '{params.dataset_name}'",
                chunk_id=f"DUP-GRP-{group_counter}",
                page_number=1,
                citation_text=f"Group {group_counter} ({', '.join(ids)}): {reason}",
                relevance_score=confidence,
            )
        )

    validation_messages = list(auth_warnings)
    if skipped_empty:
        validation_messages.append(
            f"Skipped {skipped_empty} record(s) with empty values across all match_fields."
        )

    total_duplicate_records = sum(g.record_count for g in groups)
    summary = (
        f"Found {len(groups)} duplicate group(s) ({total_duplicate_records} record(s)) "
        f"in '{params.dataset_name}' on fields {match_fields}."
        if groups
        else f"No duplicates found in '{params.dataset_name}' on fields {match_fields}."
    )

    response = ToolStandardResponse(
        status="success",
        summary=summary,
        data={
            "dataset_name": params.dataset_name,
            "match_fields": match_fields,
            "normalize": params.normalize,
            "scanned_records": len(records),
            "skipped_empty_records": skipped_empty,
            "duplicate_group_count": len(groups),
            "duplicate_groups": [g.model_dump(mode="json") for g in groups],
            "records_mutated": False,
            "auth_verified": auth_verified,
            "auth_state": auth_res.auth_state,
        },
        validation_messages=validation_messages,
        evidence=evidence,
        constraints=[],
        approval_required=False,
        correlation_id=correlation_id,
    )

    log_tool_execution(
        correlation_id=correlation_id,
        tool_name="detect_duplicates",
        caller_roles=effective_roles,
        actor_id=actor_id,
        auth_verified=auth_verified,
        status=response.status,
        summary=response.summary,
        inputs=params.model_dump(mode="json"),
        outputs=response.model_dump(mode="json"),
        audit_metadata={
            "dataset_name": params.dataset_name,
            "match_fields": match_fields,
            "duplicate_group_count": len(groups),
            "auth_verified": auth_verified,
            "auth_state": auth_res.auth_state,
        },
    )

    return response


# =====================================================================
#  match_records
# =====================================================================


def _score_field(src_val: Any, cand_val: Any, mode: str) -> tuple[float, str]:
    """Compare one source vs candidate field deterministically under *mode*."""
    s_raw = _raw_str(src_val)
    c_raw = _raw_str(cand_val)

    if mode == "exact":
        if s_raw == c_raw and s_raw != "":
            return 1.0, "exact_equal"
        return 0.0, "exact_mismatch"

    s_norm = normalize_text(s_raw)
    c_norm = normalize_text(c_raw)
    if mode == "normalized":
        if s_norm == c_norm and s_norm != "":
            return 1.0, "normalized_equal"
        return 0.0, "normalized_mismatch"

    # Fuzzy mode: exact normalized equality or token Jaccard similarity
    if not s_norm or not c_norm:
        return 0.0, "empty"
    if s_norm == c_norm:
        return 1.0, "normalized_equal"
    s_tokens = tokenize_text(s_norm)
    c_tokens = tokenize_text(c_norm)
    if not s_tokens or not c_tokens:
        return 0.0, "no_tokens"
    union = s_tokens | c_tokens
    inter = s_tokens & c_tokens
    if not inter:
        return 0.0, "disjoint_tokens"
    jaccard = round(len(inter) / len(union), 4)
    return jaccard, f"token_jaccard={jaccard:.4f} (shared={sorted(inter)})"


def match_records(params: MatchRecordsInput) -> ToolStandardResponse:
    """
    Match a ``source_record`` against target records using exact, normalized,
    or fuzzy token-Jaccard matching.

    Preserves ambiguity (``is_ambiguous=True`` / ``status='needs_review'``)
    and never forces a match when evidence is insufficient or tied.
    """
    correlation_id = params.correlation_id or str(uuid.uuid4())
    auth_res, access_allowed, auth_err_code, auth_warnings = _authorize_m2_dataset_access(
        params.caller_roles, params.auth_context, params.dataset_name
    )
    effective_roles = auth_res.effective_roles if access_allowed else params.caller_roles
    actor_id = auth_res.actor_id
    auth_verified = auth_res.auth_verified

    if not access_allowed:
        err_code = auth_err_code or "UNVERIFIED_AUTH_CONTEXT"
        summary = (
            auth_warnings[-1]
            if auth_warnings
            else f"{err_code}: Caller is not authorized to match records in '{params.dataset_name}'."
        )
        response = ToolStandardResponse(
            status="blocked",
            summary=summary,
            data={
                "error_code": err_code,
                "dataset_name": params.dataset_name,
                "auth_verified": auth_verified,
                "auth_state": auth_res.auth_state,
            },
            validation_messages=auth_warnings,
            evidence=[],
            constraints=[],
            approval_required=False,
            error_code=err_code,
            correlation_id=correlation_id,
        )
        log_tool_execution(
            correlation_id=correlation_id,
            tool_name="match_records",
            caller_roles=params.caller_roles,
            actor_id=actor_id,
            auth_verified=auth_verified,
            status=response.status,
            error_code=response.error_code,
            summary=response.summary,
            inputs=params.model_dump(mode="json"),
            outputs=response.model_dump(mode="json"),
            audit_metadata={
                "dataset_name": params.dataset_name,
                "auth_verified": auth_verified,
                "auth_state": auth_res.auth_state,
            },
        )
        return response

    try:
        candidates, columns = _load_target_data(
            params.dataset_name, params.target_records
        )
    except DatasetLoadError as exc:
        error_code = _dataset_load_error_code(exc)
        response = ToolStandardResponse(
            status="failed",
            summary=f"{error_code}: {exc}",
            data={"error_code": error_code, "dataset_name": params.dataset_name},
            validation_messages=auth_warnings + [str(exc)],
            evidence=[],
            constraints=[],
            approval_required=False,
            error_code=error_code,
            correlation_id=correlation_id,
        )
        log_tool_execution(
            correlation_id=correlation_id,
            tool_name="match_records",
            caller_roles=effective_roles,
            actor_id=actor_id,
            auth_verified=auth_verified,
            status=response.status,
            error_code=response.error_code,
            summary=response.summary,
            inputs=params.model_dump(mode="json"),
            outputs=response.model_dump(mode="json"),
        )
        return response

    match_fields = [f.strip() for f in params.match_fields]
    missing_cols = [f for f in match_fields if f not in columns]
    if missing_cols:
        msg = (
            f"Field(s) {missing_cols} not found in '{params.dataset_name}'. "
            f"Available columns: {columns}."
        )
        response = ToolStandardResponse(
            status="failed",
            summary=f"INVALID_MATCH_FIELDS: {msg}",
            data={"error_code": "INVALID_MATCH_FIELDS", "missing_fields": missing_cols},
            validation_messages=auth_warnings + [msg],
            evidence=[],
            constraints=[],
            approval_required=False,
            error_code="INVALID_MATCH_FIELDS",
            correlation_id=correlation_id,
        )
        log_tool_execution(
            correlation_id=correlation_id,
            tool_name="match_records",
            caller_roles=effective_roles,
            actor_id=actor_id,
            auth_verified=auth_verified,
            status=response.status,
            error_code=response.error_code,
            summary=response.summary,
            inputs=params.model_dump(mode="json"),
            outputs=response.model_dump(mode="json"),
        )
        return response

    missing_src = [
        f
        for f in match_fields
        if f not in params.source_record or normalize_text(params.source_record.get(f)) == ""
    ]
    if missing_src:
        msg = f"source_record is missing non-empty values for match_fields: {missing_src}."
        response = ToolStandardResponse(
            status="failed",
            summary=f"INSUFFICIENT_MATCH_CRITERIA: {msg}",
            data={
                "error_code": "INSUFFICIENT_MATCH_CRITERIA",
                "missing_source_fields": missing_src,
            },
            validation_messages=auth_warnings + [msg],
            evidence=[],
            constraints=[],
            approval_required=False,
            error_code="INSUFFICIENT_MATCH_CRITERIA",
            correlation_id=correlation_id,
        )
        log_tool_execution(
            correlation_id=correlation_id,
            tool_name="match_records",
            caller_roles=effective_roles,
            actor_id=actor_id,
            auth_verified=auth_verified,
            status=response.status,
            error_code=response.error_code,
            summary=response.summary,
            inputs=params.model_dump(mode="json"),
            outputs=response.model_dump(mode="json"),
        )
        return response

    scored_results: list[tuple[int, MatchResult]] = []
    for idx, cand in enumerate(candidates):
        field_scores: dict[str, float] = {}
        reasons: list[str] = []
        matched: list[str] = []

        for field in match_fields:
            score, reason = _score_field(
                params.source_record.get(field),
                cand.get(field),
                params.match_mode,
            )
            field_scores[field] = score
            reasons.append(f"{field}: {reason}")
            if score > 0:
                matched.append(field)

        if params.match_mode in ("exact", "normalized"):
            if all(s == 1.0 for s in field_scores.values()):
                overall_score = 1.0
            else:
                overall_score = 0.0
        else:
            overall_score = round(sum(field_scores.values()) / len(match_fields), 4)

        if overall_score > 0.0:
            scored_results.append(
                (
                    idx,
                    MatchResult(
                        record=cand,
                        match_score=overall_score,
                        field_scores=field_scores,
                        match_explanation="; ".join(reasons),
                        matched_fields=matched,
                        is_ambiguous=False,
                    ),
                )
            )

    scored_results.sort(key=lambda pair: pair[1].match_score, reverse=True)
    limited = scored_results[: params.max_results]

    matches = [item for _, item in limited]
    ambiguous = False
    selected_match: Optional[dict[str, Any]] = None

    if matches:
        top_score = matches[0].match_score
        tied_top = [m for m in matches if m.match_score == top_score]
        if len(tied_top) > 1:
            ambiguous = True
            for m in tied_top:
                m.is_ambiguous = True
        elif top_score == 1.0 or len(matches) == 1:
            selected_match = matches[0].record

    evidence: list[CitationEvidence] = [
        CitationEvidence(
            document_id=params.dataset_name,
            document_title=f"Dataset '{params.dataset_name}'",
            chunk_id=f"MATCH-{_record_identifier(m.record, idx)}",
            page_number=1,
            citation_text=f"score={m.match_score}: {m.match_explanation}",
            relevance_score=m.match_score,
        )
        for idx, m in limited
    ]

    validation_messages = list(auth_warnings)
    if not matches:
        status = "success"
        approval_required = False
        summary = (
            f"No matching records found in '{params.dataset_name}' under "
            f"mode='{params.match_mode}'; no match was forced."
        )
    elif ambiguous:
        status = "needs_review"
        approval_required = True
        validation_messages.append(
            f"Ambiguous match: multiple candidates in '{params.dataset_name}' tied at "
            f"top score {matches[0].match_score:.4f}; manual selection is required."
        )
        summary = (
            f"Found {len(matches)} candidate(s) in '{params.dataset_name}' with "
            f"ambiguous top score {matches[0].match_score:.4f}; human disambiguation required."
        )
    else:
        status = "success"
        approval_required = False
        summary = (
            f"Matched {len(matches)} record(s) in '{params.dataset_name}' "
            f"(top_score={matches[0].match_score:.4f}, mode='{params.match_mode}')."
        )

    response = ToolStandardResponse(
        status=status,
        summary=summary,
        data={
            "dataset_name": params.dataset_name,
            "match_mode": params.match_mode,
            "match_fields": match_fields,
            "match_found": bool(matches),
            "matched_count": len(matches),
            "ambiguous": ambiguous,
            "selected_match": selected_match,
            "matches": [m.model_dump(mode="json") for m in matches],
            "auth_verified": auth_verified,
            "auth_state": auth_res.auth_state,
        },
        validation_messages=validation_messages,
        evidence=evidence,
        constraints=[],
        approval_required=approval_required,
        correlation_id=correlation_id,
    )

    log_tool_execution(
        correlation_id=correlation_id,
        tool_name="match_records",
        caller_roles=effective_roles,
        actor_id=actor_id,
        auth_verified=auth_verified,
        status=response.status,
        summary=response.summary,
        inputs=params.model_dump(mode="json"),
        outputs=response.model_dump(mode="json"),
        audit_metadata={
            "dataset_name": params.dataset_name,
            "match_mode": params.match_mode,
            "matched_count": len(matches),
            "ambiguous": ambiguous,
            "auth_verified": auth_verified,
            "auth_state": auth_res.auth_state,
        },
    )

    return response
