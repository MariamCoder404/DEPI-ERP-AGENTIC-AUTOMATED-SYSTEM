"""
Milestone 1 — Policy Tools
============================
Implements ``retrieve_policy`` and ``validate_policy_compliance`` backed by the
approved SmartERP dataset (``policies.csv``, ``contracts.csv``, ``budgets.csv``,
``leave_balances.csv``) via the read-only ``dataset_loader`` repository.

All policy rules and monetary thresholds (in **EGP**) are grounded in the
project dataset and SDD requirements—no stochastic LLM inference and no
invented thresholds or currency assumptions.

Owner: Abdelrahman Rizk
"""

from __future__ import annotations

import functools
import math
import re
import uuid
from datetime import date
from typing import Any, Optional

from abdelrahman.milestone_1.schemas.m1_schemas import (
    CitationEvidence,
    ConstraintEvaluation,
    RetrievePolicyInput,
    ToolStandardResponse,
    ValidatePolicyInput,
)
from abdelrahman.milestone_1.utils.audit_logger import log_tool_execution
from abdelrahman.milestone_1.utils.auth_helpers import (
    AuthResolution,
    DEPT_ID_TO_DOMAIN,
    get_dev_unverified_caller_roles_state,
    lookup_employee_profile,
    resolve_identity_context,
)
from abdelrahman.milestone_1.utils.dataset_loader import (
    load_dataset_records,
    normalize_text,
    parse_finite_float as _parse_finite_float,
    tokenize_text,
)


# =====================================================================
# Role, Department & Scope Normalization
# =====================================================================

_DEPT_ID_TO_DOMAIN: dict[str, str] = DEPT_ID_TO_DOMAIN

# Maps dataset access_scope tags (from policies.csv / contracts.csv) to
# normalized RBAC tokens. Domain-specific manager roles MUST NOT inherit
# privileges across unrelated departments via generic "manager".
_SCOPE_TO_ROLES: dict[str, set[str]] = {
    "all": {
        "employee",
        "manager",
        "approver",
        "admin",
        "procurement",
        "procurement officer",
        "procurement manager",
        "finance",
        "finance manager",
        "accounts payable",
        "cfo",
        "hr",
        "hr manager",
        "inventory",
        "inventory manager",
        "sales",
        "sales manager",
    },
    "employee": {
        "employee",
        "manager",
        "approver",
        "admin",
        "hr",
        "hr manager",
        "procurement",
        "procurement officer",
        "procurement manager",
        "finance",
        "finance manager",
        "accounts payable",
        "cfo",
        "inventory",
        "inventory manager",
        "sales",
        "sales manager",
    },
    # Restricted "manager" token: enterprise-wide admin/CFO plus department-resolved
    # manager scopes added dynamically from verified employees.csv attribution.
    "manager": {
        "admin",
        "cfo",
    },
    "finance": {
        "finance",
        "finance manager",
        "accounts payable",
        "cfo",
        "admin",
    },
    "procurement": {
        "procurement",
        "procurement officer",
        "procurement manager",
        "admin",
    },
    "hr": {
        "hr",
        "hr manager",
        "admin",
    },
    "inventory": {
        "inventory",
        "inventory manager",
        "admin",
    },
    "sales": {
        "sales",
        "sales manager",
        "admin",
    },
}

_DEPARTMENT_SCOPED_MANAGERS: dict[str, str] = {
    "hr manager": "hr",
    "sales manager": "sales",
    "inventory manager": "inventory",
    "finance manager": "finance",
    "procurement manager": "procurement",
}

_STOPWORDS: set[str] = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "before",
    "by",
    "for",
    "from",
    "in",
    "is",
    "may",
    "must",
    "not",
    "of",
    "on",
    "or",
    "per",
    "policies",
    "policy",
    "require",
    "requires",
    "rule",
    "rules",
    "the",
    "their",
    "to",
    "what",
    "which",
    "with",
}


def _lookup_employee_profile(actor_id: Optional[str]) -> Optional[dict[str, Any]]:
    """Resolve an employee profile from ``employees.csv`` if *actor_id* is present."""
    return lookup_employee_profile(actor_id)


def _parse_access_roles(access_scope: str) -> set[str]:
    """Expand comma-separated access_scope strings into normalized role names."""
    roles: set[str] = set()
    for token in access_scope.split(","):
        scope = normalize_text(token)
        if not scope:
            continue
        roles.update(_SCOPE_TO_ROLES.get(scope, {scope}))
    return roles


def _effective_read_roles_for_identity(
    auth_res: AuthResolution,
    actor_profile: Optional[dict[str, Any]],
) -> tuple[set[str], bool, list[str]]:
    """
    Determine eligible RBAC role tokens for ``retrieve_policy``.

    Returns ``(role_tokens, public_all_only, messages)``.
    Unverified callers cannot access restricted (non-``all``) policies unless
    trusted application config explicitly enables development compatibility.
    """
    notes: list[str] = []
    if auth_res.auth_state == "verified":
        if actor_profile is not None and not actor_profile["active"]:
            return (
                set(),
                False,
                [
                    f"Authenticated employee '{auth_res.actor_id}' is marked inactive "
                    "in employees.csv; access denied."
                ],
            )
        expanded: set[str] = set()
        for raw_role in auth_res.trusted_roles:
            norm = normalize_text(raw_role)
            if not norm:
                continue
            if norm in {"manager", "approver"}:
                if actor_profile is not None and actor_profile["department_domain"]:
                    expanded.add(actor_profile["department_domain"])
                    expanded.add("employee")
                else:
                    expanded.add("employee")
                    notes.append(
                        "Generic 'manager'/'approver' role without employees.csv department "
                        "attribution cannot unlock department-restricted policies."
                    )
            else:
                expanded.add(norm)
        return expanded, False, notes

    # Missing auth_context
    claimed = {normalize_text(r) for r in auth_res.effective_roles if normalize_text(r)}
    dev_enabled, _cfg_warn = get_dev_unverified_caller_roles_state()
    if dev_enabled:
        safe_claimed = {
            r
            for r in claimed
            if r not in {"manager", "approver"}
        }
        if claimed & {"manager", "approver"}:
            safe_claimed.add("employee")
        notes.append(
            "Development compatibility mode enabled via SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES."
        )
        return safe_claimed, False, notes

    # Fail-safe default: missing AuthContext may only inspect company-wide access_scope="all"
    eligible_all = claimed & _SCOPE_TO_ROLES["all"]
    return eligible_all, True, notes


def _infer_policy_domains(policy_id: str, title: str, content: str) -> set[str]:
    """Infer policy domains from approved policies.csv metadata."""
    text = f"{title} {content}".lower()
    domains: set[str] = set()
    if "procurement" in text or "supplier" in text or "purchase order" in text:
        domains.add("procurement")
    if "budget" in text or "invoice" in text or "payment" in text:
        domains.add("finance")
    if "inventory" in text or "replenishment" in text or "stock" in text:
        domains.add("inventory")
    if "leave" in text or "annual leave" in text:
        domains.add("hr")
    if "discount" in text or "sales" in text:
        domains.add("sales")
    if "data access" in text or "authorized for their role" in text:
        domains.add("governance")
    if not domains:
        domains.add("general")
    return domains


@functools.lru_cache(maxsize=1)
def _load_policy_index() -> tuple[dict[str, Any], ...]:
    """
    Build deterministic searchable index from ``policies.csv`` and
    ``contracts.csv``.
    """
    chunks: list[dict[str, Any]] = []

    for row in load_dataset_records("policies"):
        policy_id = row["policy_id"].strip()
        title = row["title"].strip()
        content = row["content"].strip()
        version = row.get("version", "").strip()
        access_roles = _parse_access_roles(row.get("access_scope", ""))
        domains = _infer_policy_domains(policy_id, title, content)
        keywords = (tokenize_text(f"{policy_id} {title} {content}") - _STOPWORDS) | domains
        # Helpful domain-level terms present in policy concepts
        if policy_id == "POL-001":
            keywords.update({"threshold", "limit", "spending"})
        if policy_id == "POL-007":
            keywords.update({"mismatch", "reconciliation", "discrepancy"})

        chunks.append(
            {
                "id": policy_id,
                "source": "policies.csv",
                "raw_scope": normalize_text(row.get("access_scope", "")),
                "domains": domains,
                "access_roles": access_roles,
                "keywords": keywords,
                "citation": CitationEvidence(
                    document_id=policy_id,
                    document_title=f"{title} ({version})" if version else title,
                    chunk_id=f"{policy_id}-C01",
                    page_number=1,
                    citation_text=content,
                    relevance_score=1.0,
                ),
            }
        )

    for row in load_dataset_records("contracts"):
        contract_id = row["contract_id"].strip()
        supplier_id = row["supplier_id"].strip()
        title = row["title"].strip()
        clause = row["clause"].strip()
        eff = row.get("effective_date", "").strip()
        exp = row.get("expiry_date", "").strip()
        access_roles = _parse_access_roles(row.get("access_scope", ""))
        domains = {"procurement", "contracts"}
        keywords = (
            tokenize_text(f"{contract_id} {supplier_id} {title} {clause}")
            - _STOPWORDS
        ) | {"contract", "terms", "moq", "supplier", "procurement"}

        citation_body = (
            f"{clause} (Supplier: {supplier_id}, Effective: {eff} to {exp})"
        )
        chunks.append(
            {
                "id": contract_id,
                "source": "contracts.csv",
                "raw_scope": normalize_text(row.get("access_scope", "")),
                "domains": domains,
                "access_roles": access_roles,
                "keywords": keywords,
                "citation": CitationEvidence(
                    document_id=contract_id,
                    document_title=title,
                    chunk_id=f"{contract_id}-C01",
                    page_number=1,
                    citation_text=citation_body,
                    relevance_score=1.0,
                ),
            }
        )

    return tuple(chunks)


def _get_citation_by_id(doc_id: str) -> Optional[CitationEvidence]:
    """Fetch a CitationEvidence entry for a policy/contract ID from the index."""
    for chunk in _load_policy_index():
        if chunk["id"] == doc_id:
            return chunk["citation"].model_copy()
    return None


# =====================================================================
#  retrieve_policy
# =====================================================================


def retrieve_policy(params: RetrievePolicyInput) -> ToolStandardResponse:
    """
    Retrieve approved policy and contract chunks matching *params.query* in
    *params.domain*, enforcing verified identity and least-privilege RBAC
    pre-filtering before returning evidence.

    Returns
    -------
    ToolStandardResponse
        ``status='success'`` with matching citations,
        ``status='blocked'`` when ``auth_context.verified=False``
        (``UNVERIFIED_AUTH_CONTEXT``) or verified context has no usable RBAC
        roles (``MISSING_RBAC_ROLES``), or ``status='failed'`` with
        ``INSUFFICIENT_EVIDENCE`` when no authorized passage matches.
    """
    correlation_id = params.correlation_id or str(uuid.uuid4())
    auth_res = resolve_identity_context(
        params.caller_roles,
        params.auth_context,
        allow_unverified_fallback=True,
    )

    if not auth_res.allowed:
        err_code = auth_res.error_code or "UNVERIFIED_AUTH_CONTEXT"
        summary = (
            "MISSING_RBAC_ROLES: Verified auth_context contains no usable RBAC roles."
            if err_code == "MISSING_RBAC_ROLES"
            else "UNVERIFIED_AUTH_CONTEXT: Caller identity could not be verified."
        )
        response = ToolStandardResponse(
            status="blocked",
            summary=summary,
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
            correlation_id=correlation_id,
        )
        log_tool_execution(
            correlation_id=correlation_id,
            tool_name="retrieve_policy",
            caller_roles=params.caller_roles,
            actor_id=auth_res.actor_id,
            auth_verified=auth_res.auth_verified,
            status=response.status,
            error_code=response.error_code,
            summary=response.summary,
            inputs=params.model_dump(mode="json"),
            outputs=response.model_dump(mode="json"),
            audit_metadata={
                "auth_verified": auth_res.auth_verified,
                "auth_state": auth_res.auth_state,
            },
        )
        return response

    actor_profile = (
        _lookup_employee_profile(auth_res.actor_id)
        if auth_res.auth_verified
        else None
    )
    read_roles, public_all_only, role_notes = _effective_read_roles_for_identity(
        auth_res, actor_profile
    )

    requested_domain = normalize_text(params.domain)
    raw_query_tokens = tokenize_text(params.query)
    query_tokens = raw_query_tokens - _STOPWORDS
    if not query_tokens:
        query_tokens = raw_query_tokens

    # 1. Domain + RBAC pre-filter (never leak unauthorized or restricted chunks)
    domain_chunks = [
        chunk
        for chunk in _load_policy_index()
        if requested_domain in chunk["domains"]
    ]
    accessible_chunks = [
        chunk
        for chunk in domain_chunks
        if (not public_all_only or chunk["raw_scope"] == "all")
        and (read_roles & chunk["access_roles"])
    ]

    withheld_for_missing_auth = (
        public_all_only
        and bool(domain_chunks)
        and any(chunk["raw_scope"] != "all" for chunk in domain_chunks)
    )

    # 2. Deterministic token overlap scoring
    scored: list[tuple[int, float, CitationEvidence]] = []
    for chunk in accessible_chunks:
        overlap_tokens = query_tokens & chunk["keywords"]
        overlap = len(overlap_tokens)
        if overlap > 0:
            score = round(
                min(1.0, overlap / max(1, len(query_tokens))),
                4,
            )
            # Prefer policies over bulk contracts on identical overlap scores
            source_priority = 1 if chunk["source"] == "policies.csv" else 0
            citation = chunk["citation"].model_copy(
                update={"relevance_score": score}
            )
            scored.append((overlap, source_priority, citation))

    scored.sort(key=lambda item: (item[0], item[1], item[2].relevance_score), reverse=True)
    top_citations = [cit for _, _, cit in scored[: params.top_k]]

    validation_messages = list(auth_res.warnings) + role_notes
    if not top_citations and withheld_for_missing_auth:
        validation_messages.append(
            "Restricted policy/contract passages require a verified AuthContext."
        )

    # 3. Build response
    if not top_citations:
        response = ToolStandardResponse(
            status="failed",
            summary=(
                "INSUFFICIENT_EVIDENCE: No authorized policy or contract passages "
                f"matched query '{params.query}' in domain '{params.domain}'."
            ),
            data={
                "error_code": "INSUFFICIENT_EVIDENCE",
                "auth_verified": auth_res.auth_verified,
                "auth_state": auth_res.auth_state,
            },
            validation_messages=validation_messages,
            evidence=[],
            constraints=[],
            approval_required=False,
            error_code="INSUFFICIENT_EVIDENCE",
            correlation_id=correlation_id,
        )
    else:
        response = ToolStandardResponse(
            status="success",
            summary=(
                f"Retrieved {len(top_citations)} authorized passage(s) for "
                f"domain '{params.domain}'."
            ),
            data={
                "matched_chunks": len(top_citations),
                "auth_verified": auth_res.auth_verified,
                "auth_state": auth_res.auth_state,
                "data_sources": ["policies.csv", "contracts.csv"],
            },
            validation_messages=validation_messages,
            evidence=top_citations,
            constraints=[],
            approval_required=False,
            correlation_id=correlation_id,
        )

    # 4. Audit
    log_tool_execution(
        correlation_id=correlation_id,
        tool_name="retrieve_policy",
        caller_roles=auth_res.effective_roles,
        actor_id=auth_res.actor_id,
        auth_verified=auth_res.auth_verified,
        status=response.status,
        error_code=response.error_code,
        summary=response.summary,
        inputs=params.model_dump(mode="json"),
        outputs=response.model_dump(mode="json"),
        audit_metadata={
            "domain": requested_domain,
            "matched_document_ids": [c.document_id for c in top_citations],
            "auth_verified": auth_res.auth_verified,
            "auth_state": auth_res.auth_state,
        },
    )

    return response


# =====================================================================
#  validate_policy_compliance
# =====================================================================

_POL_001_OFFICIAL_LIMIT_EGP = 50_000.0
_POL_006_DISCOUNT_LIMIT_PCT = 10.0

_SELF_APPROVAL_REQUESTER_KEYS: tuple[str, ...] = (
    "requested_by",
    "requester_id",
    "employee_id",
    "created_by",
    "submitted_by",
)


@functools.lru_cache(maxsize=1)
def _get_official_pol001_threshold() -> float:
    """Resolve the official POL-001 PO approval threshold (in EGP) from policies.csv."""
    for row in load_dataset_records("policies"):
        if row.get("policy_id", "").strip().upper() == "POL-001":
            match = re.search(
                r"(\d[\d,]*(?:\.\d+)?)\s*EGP",
                row.get("content", ""),
                re.IGNORECASE,
            )
            if match:
                parsed = float(match.group(1).replace(",", ""))
                if math.isfinite(parsed) and parsed > 0:
                    return parsed
    return _POL_001_OFFICIAL_LIMIT_EGP


def _has_verified_approval_authority(
    domain: str,
    auth_res: AuthResolution,
    actor_profile: Optional[dict[str, Any]],
    payload: dict[str, Any],
    *,
    target_employee_id: Optional[str] = None,
) -> tuple[bool, Optional[str]]:
    """
    Verify whether the authenticated caller holds scoped approval authority for *domain*.

    - Unverified callers never satisfy approval or review gates.
    - Unknown or missing ``actor_id`` is rejected even with explicit role claims
      (no separate admin/service-account registry exists outside ``employees.csv``).
    - Requires an active managerial/approver record in ``employees.csv`` with
      matching department attribution to prevent cross-department leakage.
    - Self-approval against requester/employee identifiers in *payload* is rejected.
    """
    if not auth_res.auth_verified or auth_res.auth_state != "verified":
        return (
            False,
            "Privileged approval requires a verified AuthContext; unverified caller roles cannot approve.",
        )

    actor_norm = auth_res.actor_id.strip().upper() if auth_res.actor_id else ""
    if not actor_norm or actor_profile is None:
        return (
            False,
            "Privileged approval requires a verified active actor in employees.csv; "
            "unknown or unattributed actor_id cannot approve (no separate admin or service-account registry exists).",
        )

    if not actor_profile["active"]:
        return (
            False,
            f"Authenticated actor '{auth_res.actor_id}' is inactive in employees.csv.",
        )

    for key in _SELF_APPROVAL_REQUESTER_KEYS:
        raw_req = payload.get(key)
        if raw_req is not None and str(raw_req).strip().upper() == actor_norm:
            return (
                False,
                f"Self-approval is not permitted: authenticated actor '{actor_norm}' matches '{key}'.",
            )
    if target_employee_id and target_employee_id.strip().upper() == actor_norm:
        return (
            False,
            f"Self-approval is not permitted: authenticated actor '{actor_norm}' matches target employee.",
        )

    if actor_profile.get("role") not in {"manager", "approver"}:
        return (
            False,
            f"Authenticated actor '{actor_norm}' holds role '{actor_profile.get('role')}' in "
            "employees.csv and lacks managerial approval authority.",
        )

    trusted = {normalize_text(r) for r in auth_res.trusted_roles if normalize_text(r)}
    has_generic_mgr = bool({"manager", "approver"} & trusted)
    actor_dept_id = actor_profile["department_id"]
    actor_dept_domain = actor_profile["department_domain"]

    if domain == "procurement":
        if "procurement manager" in trusted and actor_dept_domain == "procurement":
            return True, None
        if ({"finance manager", "cfo"} & trusted) and actor_dept_domain == "finance":
            return True, None
        target_dept = str(payload.get("department_id") or "").strip().upper()
        if has_generic_mgr or "admin" in trusted:
            if actor_dept_domain in {"procurement", "finance"}:
                return True, None
            if target_dept and actor_dept_id == target_dept:
                return True, None
        return (
            False,
            "POL-001 approval requires an active verified Procurement/Finance manager or "
            "the target department's verified manager in employees.csv.",
        )

    if domain == "sales":
        if (
            {"sales manager", "manager"} & trusted
            and actor_dept_domain == "sales"
            and actor_profile.get("role") == "manager"
        ):
            return True, None
        return (
            False,
            "POL-006 discount approval requires an active verified Sales Manager (DPT-01) in employees.csv.",
        )

    if domain == "finance":
        if ({"finance manager", "cfo", "manager", "approver"} & trusted) and actor_dept_domain == "finance":
            return True, None
        return (
            False,
            "POL-007 invoice mismatch review requires an active verified Finance Manager (DPT-04) in employees.csv.",
        )

    if domain == "hr":
        target_profile = (
            _lookup_employee_profile(target_employee_id)
            if target_employee_id
            else None
        )
        if ("hr manager" in trusted or has_generic_mgr) and actor_dept_domain == "hr":
            return True, None
        if target_profile is not None and actor_dept_id == target_profile["department_id"]:
            if has_generic_mgr:
                return True, None
            for mgr_role, role_domain in _DEPARTMENT_SCOPED_MANAGERS.items():
                if mgr_role in trusted and actor_dept_domain == role_domain:
                    return True, None
        return (
            False,
            "POL-005 leave approval requires an active verified HR Manager or the employee's verified department manager in employees.csv.",
        )

    return False, f"No approval authority rule configured for domain '{domain}'."


def _finalize_policy_response(
    *,
    correlation_id: str,
    params: ValidatePolicyInput,
    auth_res: AuthResolution,
    status: str,
    summary: str,
    data: dict[str, Any],
    validation_messages: list[str],
    evidence: list[CitationEvidence],
    constraints: list[ConstraintEvaluation],
    approval_required: bool,
    error_code: Optional[str] = None,
    audit_metadata: Optional[dict[str, Any]] = None,
) -> ToolStandardResponse:
    """Build ``ToolStandardResponse``, append persistent/in-memory audit log, and return."""
    data_payload = dict(data)
    data_payload.setdefault("auth_verified", auth_res.auth_verified)
    data_payload.setdefault("auth_state", auth_res.auth_state)
    if error_code:
        data_payload.setdefault("error_code", error_code)

    response = ToolStandardResponse(
        status=status,  # type: ignore[arg-type]
        summary=summary,
        data=data_payload,
        validation_messages=validation_messages,
        evidence=evidence,
        constraints=constraints,
        approval_required=approval_required,
        error_code=error_code,
        correlation_id=correlation_id,
    )

    meta = {
        "auth_verified": auth_res.auth_verified,
        "auth_state": auth_res.auth_state,
    }
    if audit_metadata:
        meta.update(audit_metadata)

    audit_caller_roles = (
        params.caller_roles if not auth_res.allowed else auth_res.effective_roles
    )
    log_tool_execution(
        correlation_id=correlation_id,
        tool_name="validate_policy_compliance",
        caller_roles=audit_caller_roles,
        actor_id=auth_res.actor_id,
        auth_verified=auth_res.auth_verified,
        status=response.status,
        error_code=response.error_code,
        summary=response.summary,
        inputs=params.model_dump(mode="json"),
        outputs=response.model_dump(mode="json"),
        audit_metadata=meta,
    )
    return response


def _lookup_department_budget(
    department_id: str, period: Optional[str] = None
) -> tuple[Optional[float], Optional[str], Optional[str]]:
    """
    Look up remaining budget in ``budgets.csv``.

    Returns ``(remaining_amount, currency, ambiguity_or_missing_reason)``.
    """
    dept_norm = department_id.strip().upper()
    matches = [
        row
        for row in load_dataset_records("budgets")
        if row["department_id"].strip().upper() == dept_norm
    ]
    if not matches:
        return None, None, f"No budget record found for department_id '{department_id}'."
    if period:
        period_norm = period.strip().upper()
        period_matches = [
            m for m in matches if m["period"].strip().upper() == period_norm
        ]
        if not period_matches:
            return (
                None,
                None,
                f"No budget record found for department '{department_id}' in period '{period}'.",
            )
        row = period_matches[0]
    elif len(matches) > 1:
        periods = ", ".join(m["period"] for m in matches)
        return (
            None,
            None,
            f"Multiple budget periods exist for '{department_id}' ({periods}); specify 'period'.",
        )
    else:
        row = matches[0]

    parsed_amount, err = _parse_finite_float(
        row.get("remaining_amount"),
        field_name="budgets.remaining_amount",
        min_value=0.0,
        allow_zero=True,
    )
    if err is not None or parsed_amount is None:
        return None, None, err or "Invalid budget record amount in budgets.csv."
    return parsed_amount, row.get("currency", "EGP").strip().upper(), None


def _has_mandatory_contract_policy() -> bool:
    """
    Check whether approved rules in ``policies.csv`` mandate a supplier contract.

    In the current dataset, ``policies.csv`` covers approval limits, budgets,
    leave balances, discounts, and invoice reconciliation—no mandatory supplier
    contract gate is defined in ``policies.csv``.
    """
    for row in load_dataset_records("policies"):
        text = f"{row.get('title', '')} {row.get('content', '')}".lower()
        if "contract" in text:
            return True
    return False


def _verify_contract_evidence(
    supplier_id: Optional[Any],
    contract_id: Optional[Any] = None,
    as_of_raw: Optional[Any] = None,
) -> tuple[str, Optional[dict[str, str]], Optional[CitationEvidence], str, Optional[str]]:
    """
    Retrieve and verify supplier contract evidence against ``contracts.csv``.

    Never accepts caller booleans. Validates ``supplier_id``, optional ``contract_id``
    ownership, and ``effective_date <= ref_date <= expiry_date``.
    Returns ``(status, contract_row, citation, details, error_code)``.
    """
    ref_date = date.today()
    if as_of_raw is not None and str(as_of_raw).strip():
        try:
            ref_date = date.fromisoformat(str(as_of_raw).strip())
        except ValueError:
            return (
                "invalid_date",
                None,
                None,
                f"Invalid contract reference date '{as_of_raw}'; expected ISO YYYY-MM-DD.",
                "INVALID_CONTRACT_DATE",
            )

    sup_norm = str(supplier_id).strip().upper() if supplier_id is not None else ""
    cid_norm = str(contract_id).strip().upper() if contract_id is not None else ""
    rows = load_dataset_records("contracts")

    if cid_norm:
        matching_cid = [
            row for row in rows if row.get("contract_id", "").strip().upper() == cid_norm
        ]
        if not matching_cid:
            return (
                "contract_not_found",
                None,
                None,
                f"Referenced contract_id '{cid_norm}' was not found in contracts.csv.",
                "MISSING_CONTRACT_EVIDENCE",
            )
        row = matching_cid[0]
        row_sup = row.get("supplier_id", "").strip().upper()
        if not sup_norm:
            return (
                "missing_supplier_id",
                None,
                None,
                f"Missing 'supplier_id' to verify ownership of contract '{cid_norm}'.",
                "MISSING_CONTRACT_EVIDENCE",
            )
        if row_sup != sup_norm:
            return (
                "supplier_mismatch",
                None,
                None,
                f"Contract '{cid_norm}' belongs to supplier '{row_sup}', not requested supplier '{sup_norm}'.",
                "CONTRACT_SUPPLIER_MISMATCH",
            )
        eff = date.fromisoformat(row["effective_date"].strip())
        exp = date.fromisoformat(row["expiry_date"].strip())
        if not (eff <= ref_date <= exp):
            return (
                "expired",
                row,
                _get_citation_by_id(row["contract_id"].strip()),
                f"Contract '{cid_norm}' for supplier '{sup_norm}' ({eff}..{exp}) is not active on {ref_date}.",
                "EXPIRED_CONTRACT",
            )
        return (
            "verified",
            row,
            _get_citation_by_id(row["contract_id"].strip()),
            f"Active contract {row['contract_id'].strip()} verified for {sup_norm} ({eff}..{exp}).",
            None,
        )

    if not sup_norm:
        return (
            "missing_supplier_id",
            None,
            None,
            "Missing 'supplier_id'; cannot verify supplier contract evidence in contracts.csv.",
            "MISSING_CONTRACT_EVIDENCE",
        )

    sup_rows = [
        row for row in rows if row.get("supplier_id", "").strip().upper() == sup_norm
    ]
    if not sup_rows:
        return (
            "contract_not_found",
            None,
            None,
            f"No contract record found in contracts.csv for supplier '{sup_norm}'.",
            "MISSING_CONTRACT_EVIDENCE",
        )

    expired_row: Optional[dict[str, str]] = None
    for row in sup_rows:
        eff = date.fromisoformat(row["effective_date"].strip())
        exp = date.fromisoformat(row["expiry_date"].strip())
        if eff <= ref_date <= exp:
            cit = _get_citation_by_id(row["contract_id"].strip())
            return (
                "verified",
                row,
                cit,
                f"Active contract {row['contract_id'].strip()} verified for {sup_norm} ({eff}..{exp}).",
                None,
            )
        expired_row = row

    assert expired_row is not None
    return (
        "expired",
        expired_row,
        _get_citation_by_id(expired_row["contract_id"].strip()),
        (
            f"Contract '{expired_row['contract_id'].strip()}' for supplier '{sup_norm}' "
            f"({expired_row['effective_date'].strip()}..{expired_row['expiry_date'].strip()}) "
            f"is inactive/expired on {ref_date}."
        ),
        "EXPIRED_CONTRACT",
    )


def _lookup_active_contract(
    supplier_id: str, as_of: Optional[date] = None
) -> tuple[Optional[dict[str, str]], Optional[CitationEvidence]]:
    """Look up active contract for *supplier_id* in ``contracts.csv``."""
    status_val, row, cit, _details, _err = _verify_contract_evidence(
        supplier_id=supplier_id,
        as_of_raw=as_of.isoformat() if as_of else None,
    )
    if status_val == "verified":
        return row, cit
    return None, None


def _lookup_leave_balance(
    employee_id: str, leave_type: str
) -> tuple[Optional[float], bool, Optional[str]]:
    """
    Look up leave balance in ``leave_balances.csv``.

    Returns ``(balance, employee_found, error_reason)``.
    """
    emp_norm = employee_id.strip().upper()
    col_map = {
        "annual": "annual_leave_balance",
        "sick": "sick_leave_balance",
        "unpaid": "unpaid_leave_balance",
    }
    col = col_map.get(normalize_text(leave_type))
    for row in load_dataset_records("leave_balances"):
        if row["employee_id"].strip().upper() == emp_norm:
            if not col:
                return None, True, f"Unsupported leave_type column for '{leave_type}'."
            parsed, err = _parse_finite_float(
                row.get(col),
                field_name=col,
                min_value=0.0,
                allow_zero=True,
            )
            if err is not None or parsed is None:
                return None, True, err or f"Invalid '{col}' value in leave_balances.csv."
            return parsed, True, None
    return None, False, f"No leave balance record found for employee_id '{employee_id}'."


def _infer_action_type(payload: dict[str, Any]) -> Optional[str]:
    """Determine action category from explicit action_type or grounded payload keys."""
    explicit = payload.get("action_type")
    if isinstance(explicit, str) and explicit.strip():
        return normalize_text(explicit)
    if "amount" in payload:
        return "purchase_order"
    if "discount_percent" in payload:
        return "sales_discount"
    if "leave_type" in payload or "days" in payload:
        return "leave_request"
    if "invoice_amount" in payload or "has_amount_mismatch" in payload:
        return "invoice_payment"
    return None


def validate_policy_compliance(
    params: ValidatePolicyInput,
) -> ToolStandardResponse:
    """
    Evaluate a proposed ERP action against approved SmartERP policy rules
    from ``policies.csv``, ``contracts.csv``, and ``budgets.csv``.

    Distinguishes:
        - ``success`` (allowed)
        - ``pending_approval`` (approval required)
        - ``blocked`` (policy violation or failed verification)
        - ``clarification_required`` (missing context, unresolved rule, or unsupported currency)
        - ``failed`` (invalid numeric inputs)
    """
    correlation_id = params.correlation_id or str(uuid.uuid4())
    auth_res = resolve_identity_context(
        params.caller_roles,
        params.auth_context,
        allow_unverified_fallback=True,
    )

    if not auth_res.allowed:
        err_code = auth_res.error_code or "UNVERIFIED_AUTH_CONTEXT"
        summary = (
            "MISSING_RBAC_ROLES: Verified auth_context contains no usable RBAC roles."
            if err_code == "MISSING_RBAC_ROLES"
            else "UNVERIFIED_AUTH_CONTEXT: Caller identity could not be verified."
        )
        return _finalize_policy_response(
            correlation_id=correlation_id,
            params=params,
            auth_res=auth_res,
            status="blocked",
            summary=summary,
            data={"error_code": err_code},
            validation_messages=list(auth_res.warnings),
            evidence=list(params.context_evidence),
            constraints=[],
            approval_required=False,
            error_code=err_code,
        )

    actor_profile = (
        _lookup_employee_profile(auth_res.actor_id)
        if auth_res.auth_verified
        else None
    )
    if actor_profile is not None and not actor_profile["active"]:
        return _finalize_policy_response(
            correlation_id=correlation_id,
            params=params,
            auth_res=auth_res,
            status="blocked",
            summary=(
                f"INACTIVE_ACTOR: Authenticated employee '{auth_res.actor_id}' "
                "is marked inactive in employees.csv."
            ),
            data={"error_code": "INACTIVE_ACTOR"},
            validation_messages=list(auth_res.warnings)
            + [
                f"Employee '{auth_res.actor_id}' is inactive in employees.csv and cannot execute or approve actions."
            ],
            evidence=list(params.context_evidence),
            constraints=[],
            approval_required=False,
            error_code="INACTIVE_ACTOR",
        )

    payload = params.action_payload
    validation_messages: list[str] = list(auth_res.warnings)
    if auth_res.auth_state == "missing_auth_context" and params.caller_roles:
        validation_messages.append(
            "Caller-supplied roles without a verified AuthContext cannot satisfy approval or review gates."
        )
    constraints: list[ConstraintEvaluation] = []
    evidence: list[CitationEvidence] = list(params.context_evidence)
    seen_doc_ids: set[str] = {e.document_id for e in evidence}

    def _attach_evidence(doc_id: str) -> None:
        if doc_id in seen_doc_ids:
            return
        cit = _get_citation_by_id(doc_id)
        if cit is not None:
            evidence.append(cit)
            seen_doc_ids.add(doc_id)

    if not payload:
        return _finalize_policy_response(
            correlation_id=correlation_id,
            params=params,
            auth_res=auth_res,
            status="clarification_required",
            summary="action_payload is empty; provide action details to evaluate compliance.",
            data={"evaluated_rules": 0, "error_code": "MISSING_ACTION_PAYLOAD"},
            validation_messages=validation_messages + ["action_payload must not be empty."],
            evidence=evidence,
            constraints=[],
            approval_required=False,
            error_code="MISSING_ACTION_PAYLOAD",
        )

    action_type = _infer_action_type(payload)
    if action_type is None:
        return _finalize_policy_response(
            correlation_id=correlation_id,
            params=params,
            auth_res=auth_res,
            status="clarification_required",
            summary=(
                "Unable to determine applicable policy rules: specify 'action_type' "
                "('purchase_order', 'sales_discount', 'leave_request', 'invoice_payment') "
                "and required action attributes."
            ),
            data={"evaluated_rules": 0, "error_code": "MISSING_POLICY_CONTEXT"},
            validation_messages=validation_messages
            + ["No recognized action_type or rule inputs found in action_payload."],
            evidence=evidence,
            constraints=[],
            approval_required=False,
            error_code="MISSING_POLICY_CONTEXT",
        )

    approval_required = False
    hard_block = False
    needs_clarification = False
    simulation_review_required = False
    error_code: Optional[str] = None
    extra_data: dict[str, Any] = {}
    extra_audit_meta: dict[str, Any] = {}

    # ── Purchase / Procurement actions (POL-001, POL-002, contracts.csv) ──
    if action_type in {"purchase_order", "create_purchase_order", "procurement", "purchase"}:
        if "amount" not in payload or payload["amount"] is None:
            needs_clarification = True
            error_code = "MISSING_AMOUNT"
            validation_messages.append("Missing 'amount' in action_payload for purchase evaluation.")
            proposed_amount = 0.0
        else:
            proposed_amount_opt, amount_err = _parse_finite_float(
                payload["amount"],
                field_name="amount",
                min_value=0.0,
                allow_zero=True,
            )
            if amount_err is not None or proposed_amount_opt is None:
                return _finalize_policy_response(
                    correlation_id=correlation_id,
                    params=params,
                    auth_res=auth_res,
                    status="failed",
                    summary="Invalid 'amount' in action_payload; expected a finite non-negative number.",
                    data={"error_code": "INVALID_AMOUNT"},
                    validation_messages=validation_messages + [amount_err or f"Invalid amount value: {payload['amount']!r}"],
                    evidence=evidence,
                    constraints=[],
                    approval_required=False,
                    error_code="INVALID_AMOUNT",
                )
            proposed_amount = proposed_amount_opt

        action_currency = str(
            payload.get("currency") or params.currency or "EGP"
        ).strip().upper()

        _attach_evidence("POL-001")
        _attach_evidence("POL-002")

        official_limit = _get_official_pol001_threshold()
        if action_currency != "EGP":
            needs_clarification = True
            error_code = error_code or "UNSUPPORTED_CURRENCY"
            constraints.append(
                ConstraintEvaluation(
                    rule_id="CUR-01",
                    rule_name="Currency Policy Coverage",
                    passed=False,
                    details=(
                        f"Action currency is '{action_currency}', whereas POL-001 "
                        f"({official_limit:,.2f} EGP) and departmental "
                        "budgets are defined exclusively in EGP with no approved FX conversion rule."
                    ),
                    required_role=None,
                )
            )
        else:
            # Rule POL-001: Official 50,000 EGP ceiling; caller can tighten but never weaken
            if params.spending_threshold_limit > official_limit:
                threshold = official_limit
                validation_messages.append(
                    f"Caller-supplied spending_threshold_limit={params.spending_threshold_limit:,.2f} EGP "
                    f"cannot exceed official POL-001 threshold ({official_limit:,.2f} EGP); enforced official limit."
                )
            elif params.spending_threshold_limit < official_limit:
                threshold = params.spending_threshold_limit
                validation_messages.append(
                    f"Enforcing stricter caller spending_threshold_limit={threshold:,.2f} EGP "
                    f"(official POL-001 threshold is {official_limit:,.2f} EGP)."
                )
            else:
                threshold = official_limit

            has_approver_auth, auth_denial_reason = _has_verified_approval_authority(
                "procurement", auth_res, actor_profile, payload
            )
            has_self_reported_approval = bool(
                payload.get("approved_by") is not None and str(payload.get("approved_by")).strip()
            ) or payload.get("manager_approved") is True
            if has_self_reported_approval and not has_approver_auth:
                validation_messages.append(
                    "Self-reported approval fields ('approved_by'/'manager_approved') are ignored; "
                    "verified manager AuthContext is required (POL-001)."
                )

            if proposed_amount > threshold:
                if has_approver_auth:
                    constraints.append(
                        ConstraintEvaluation(
                            rule_id="POL-001",
                            rule_name="Procurement Approval Policy",
                            passed=True,
                            details=(
                                f"Amount {proposed_amount:,.2f} EGP exceeds "
                                f"{threshold:,.2f} EGP threshold, and verified manager/approver "
                                "authorization is present."
                            ),
                            required_role="manager",
                        )
                    )
                else:
                    approval_required = True
                    if auth_res.auth_verified and auth_denial_reason:
                        validation_messages.append(auth_denial_reason)
                    constraints.append(
                        ConstraintEvaluation(
                            rule_id="POL-001",
                            rule_name="Procurement Approval Policy",
                            passed=False,
                            details=(
                                f"Amount {proposed_amount:,.2f} EGP exceeds "
                                f"{threshold:,.2f} EGP threshold. Verified manager approval is "
                                "required before PO creation (POL-001)."
                            ),
                            required_role="manager",
                        )
                    )
            else:
                constraints.append(
                    ConstraintEvaluation(
                        rule_id="POL-001",
                        rule_name="Procurement Approval Policy",
                        passed=True,
                        details=(
                            f"Amount {proposed_amount:,.2f} EGP is within the "
                            f"{threshold:,.2f} EGP manager approval threshold."
                        ),
                        required_role=None,
                    )
                )

            # Rule POL-002: Purchases must not exceed remaining department budget
            remaining_budget: Optional[float] = None
            budget_issue: Optional[str] = None
            if payload.get("remaining_budget") is not None:
                parsed_caller_budget, caller_budget_err = _parse_finite_float(
                    payload["remaining_budget"],
                    field_name="remaining_budget",
                    min_value=0.0,
                    allow_zero=True,
                )
                if caller_budget_err is not None or parsed_caller_budget is None:
                    return _finalize_policy_response(
                        correlation_id=correlation_id,
                        params=params,
                        auth_res=auth_res,
                        status="failed",
                        summary="Invalid 'remaining_budget' in action_payload; expected a finite non-negative number.",
                        data={"error_code": "INVALID_BUDGET"},
                        validation_messages=validation_messages + [caller_budget_err or "Invalid remaining_budget."],
                        evidence=evidence,
                        constraints=constraints,
                        approval_required=approval_required,
                        error_code="INVALID_BUDGET",
                    )
            else:
                parsed_caller_budget = None

            dept_raw = payload.get("department_id")
            dept_id = str(dept_raw).strip() if isinstance(dept_raw, str) else ""
            if dept_id:
                remaining_budget, bud_currency, budget_issue = _lookup_department_budget(
                    dept_id,
                    payload.get("period"),
                )
                if bud_currency and bud_currency != "EGP":
                    budget_issue = f"Department budget currency '{bud_currency}' does not match EGP."
                    remaining_budget = None
                if parsed_caller_budget is not None:
                    validation_messages.append(
                        "Caller-supplied 'remaining_budget' was ignored because 'department_id' "
                        "is grounded against budgets.csv."
                    )

            if remaining_budget is not None:
                if proposed_amount > remaining_budget:
                    hard_block = True
                    error_code = "BUDGET_EXCEEDED"
                    constraints.append(
                        ConstraintEvaluation(
                            rule_id="POL-002",
                            rule_name="Budget Control Policy",
                            passed=False,
                            details=(
                                f"Purchase amount {proposed_amount:,.2f} EGP exceeds "
                                f"remaining department budget of {remaining_budget:,.2f} EGP (POL-002)."
                            ),
                            required_role="Finance Manager",
                        )
                    )
                else:
                    constraints.append(
                        ConstraintEvaluation(
                            rule_id="POL-002",
                            rule_name="Budget Control Policy",
                            passed=True,
                            details=(
                                f"Purchase amount {proposed_amount:,.2f} EGP is within "
                                f"remaining budget ({remaining_budget:,.2f} EGP)."
                            ),
                            required_role=None,
                        )
                    )
            elif proposed_amount > 0:
                if not dept_id and params.allow_what_if_simulation and parsed_caller_budget is not None:
                    extra_data["non_authoritative_simulation"] = True
                    extra_data["simulated_remaining_budget"] = parsed_caller_budget
                    extra_audit_meta["non_authoritative_simulation"] = True
                    if proposed_amount > parsed_caller_budget:
                        hard_block = True
                        error_code = "BUDGET_EXCEEDED"
                        constraints.append(
                            ConstraintEvaluation(
                                rule_id="POL-002",
                                rule_name="Budget Control Policy (Simulation)",
                                passed=False,
                                details=(
                                    f"Non-authoritative simulation: purchase amount {proposed_amount:,.2f} EGP "
                                    f"exceeds caller-supplied budget of {parsed_caller_budget:,.2f} EGP."
                                ),
                                required_role="Finance Manager",
                            )
                        )
                    else:
                        simulation_review_required = True
                        error_code = error_code or "SIMULATION_MODE_NON_AUTHORITATIVE"
                        validation_messages.append(
                            "Evaluated using caller-supplied 'remaining_budget' in explicit what-if simulation mode; "
                            "cannot produce an authoritative 'allowed' decision without 'department_id' in budgets.csv."
                        )
                        constraints.append(
                            ConstraintEvaluation(
                                rule_id="POL-002",
                                rule_name="Budget Control Policy (Simulation)",
                                passed=False,
                                details=(
                                    f"Non-authoritative simulation: hypothetical remaining_budget {parsed_caller_budget:,.2f} EGP "
                                    f"covers {proposed_amount:,.2f} EGP, but authoritative compliance requires 'department_id' from budgets.csv."
                                ),
                                required_role=None,
                            )
                        )
                else:
                    needs_clarification = True
                    error_code = error_code or "MISSING_BUDGET_CONTEXT"
                    if parsed_caller_budget is not None and not dept_id:
                        validation_messages.append(
                            "Caller-supplied 'remaining_budget' cannot substitute for authoritative 'department_id' lookup in budgets.csv (POL-002)."
                        )
                    constraints.append(
                        ConstraintEvaluation(
                            rule_id="POL-002",
                            rule_name="Budget Control Policy",
                            passed=False,
                            details=budget_issue
                            or (
                                "Authoritative department budget context ('department_id' in budgets.csv) "
                                "is required to verify POL-002."
                            ),
                            required_role=None,
                        )
                    )
            else:
                constraints.append(
                    ConstraintEvaluation(
                        rule_id="POL-002",
                        rule_name="Budget Control Policy",
                        passed=True,
                        details="Zero-amount action does not consume department budget.",
                        required_role=None,
                    )
                )

            # Contract evidence check grounded in contracts.csv (never trusting caller booleans)
            if "has_contract_evidence" in payload:
                validation_messages.append(
                    "Caller-supplied 'has_contract_evidence' boolean is ignored; supplier contracts must "
                    "be verified against contracts.csv by 'supplier_id' and active dates."
                )

            mandatory_contract_policy = _has_mandatory_contract_policy()
            as_of_raw = (
                payload.get("action_date")
                or payload.get("as_of")
                or payload.get("contract_date")
            )
            c_status, contract_row, contract_cit, c_detail, c_err = _verify_contract_evidence(
                supplier_id=payload.get("supplier_id"),
                contract_id=payload.get("contract_id"),
                as_of_raw=as_of_raw,
            )
            if c_status == "invalid_date":
                return _finalize_policy_response(
                    correlation_id=correlation_id,
                    params=params,
                    auth_res=auth_res,
                    status="failed",
                    summary="Invalid contract reference date in action_payload; expected ISO YYYY-MM-DD.",
                    data={"error_code": "INVALID_CONTRACT_DATE"},
                    validation_messages=validation_messages + [c_detail],
                    evidence=evidence,
                    constraints=constraints,
                    approval_required=approval_required,
                    error_code="INVALID_CONTRACT_DATE",
                )

            if contract_cit is not None and contract_cit.document_id not in seen_doc_ids:
                evidence.append(contract_cit)
                seen_doc_ids.add(contract_cit.document_id)

            extra_data["contract_evidence"] = {
                "status": c_status,
                "contract_id": contract_row["contract_id"].strip() if contract_row else None,
                "supplier_id": (
                    str(payload.get("supplier_id")).strip().upper()
                    if payload.get("supplier_id")
                    else None
                ),
                "access_scope": contract_row.get("access_scope", "").strip() if contract_row else None,
                "mandatory_policy_confirmed": mandatory_contract_policy,
            }

            if c_status == "verified":
                constraints.append(
                    ConstraintEvaluation(
                        rule_id="CTR-01",
                        rule_name="Supplier Contract Evidence",
                        passed=True,
                        details=(
                            f"{c_detail} (Evidence retrieved from contracts.csv; policies.csv does not define an explicit mandatory contract gate.)"
                            if not mandatory_contract_policy
                            else c_detail
                        ),
                        required_role=None,
                    )
                )
            elif c_status in {"supplier_mismatch", "expired"}:
                hard_block = True
                error_code = c_err or error_code
                validation_messages.append(c_detail)
                constraints.append(
                    ConstraintEvaluation(
                        rule_id="CTR-01",
                        rule_name="Supplier Contract Evidence",
                        passed=False,
                        details=c_detail,
                        required_role=None,
                    )
                )
            elif proposed_amount > 0:
                needs_clarification = True
                error_code = error_code or c_err or "MISSING_CONTRACT_EVIDENCE"
                policy_note = (
                    "Note: policies.csv does not explicitly define a mandatory supplier-contract rule "
                    "(CTR-01 is surfaced for evidence clarification rather than inventing a hard block)."
                )
                validation_messages.append(f"{c_detail} {policy_note}")
                constraints.append(
                    ConstraintEvaluation(
                        rule_id="CTR-01",
                        rule_name="Supplier Contract Evidence",
                        passed=False,
                        details=f"{c_detail} {policy_note}",
                        required_role=None,
                    )
                )
            else:
                constraints.append(
                    ConstraintEvaluation(
                        rule_id="CTR-01",
                        rule_name="Supplier Contract Evidence",
                        passed=True,
                        details="Zero-amount action does not require supplier contract evidence.",
                        required_role=None,
                    )
                )

    # ── Sales Discount actions (POL-006) ───────────────────────────────────
    elif action_type in {"sales_discount", "quotation", "discount"}:
        _attach_evidence("POL-006")
        if "discount_percent" not in payload or payload["discount_percent"] is None:
            needs_clarification = True
            error_code = "MISSING_DISCOUNT_PERCENT"
            validation_messages.append("Missing 'discount_percent' for discount compliance evaluation.")
        else:
            discount, discount_err = _parse_finite_float(
                payload["discount_percent"],
                field_name="discount_percent",
                min_value=0.0,
                max_value=100.0,
                allow_zero=True,
            )
            if discount_err is not None or discount is None:
                return _finalize_policy_response(
                    correlation_id=correlation_id,
                    params=params,
                    auth_res=auth_res,
                    status="failed",
                    summary="Invalid discount_percent; expected a finite number between 0 and 100.",
                    data={"error_code": "INVALID_DISCOUNT"},
                    validation_messages=validation_messages + [discount_err or "Invalid discount_percent."],
                    evidence=evidence,
                    constraints=[],
                    approval_required=False,
                    error_code="INVALID_DISCOUNT",
                )

            if discount > _POL_006_DISCOUNT_LIMIT_PCT:
                has_sales_auth, sales_denial_reason = _has_verified_approval_authority(
                    "sales", auth_res, actor_profile, payload
                )
                if payload.get("manager_approved") is True and not has_sales_auth:
                    validation_messages.append(
                        "Self-reported 'manager_approved' flag is ignored; "
                        "verified Sales Manager AuthContext is required (POL-006)."
                    )
                if has_sales_auth:
                    constraints.append(
                        ConstraintEvaluation(
                            rule_id="POL-006",
                            rule_name="Discount Policy",
                            passed=True,
                            details=(
                                f"Discount {discount:.1f}% exceeds {_POL_006_DISCOUNT_LIMIT_PCT:.0f}% "
                                "and has verified sales manager approval."
                            ),
                            required_role="Sales Manager",
                        )
                    )
                else:
                    approval_required = True
                    if auth_res.auth_verified and sales_denial_reason:
                        validation_messages.append(sales_denial_reason)
                    constraints.append(
                        ConstraintEvaluation(
                            rule_id="POL-006",
                            rule_name="Discount Policy",
                            passed=False,
                            details=(
                                f"Sales discount of {discount:.1f}% exceeds "
                                f"{_POL_006_DISCOUNT_LIMIT_PCT:.0f}% and requires verified "
                                "sales manager approval (POL-006)."
                            ),
                            required_role="Sales Manager",
                        )
                    )
            else:
                constraints.append(
                    ConstraintEvaluation(
                        rule_id="POL-006",
                        rule_name="Discount Policy",
                        passed=True,
                        details=f"Sales discount {discount:.1f}% is within the 10% limit.",
                        required_role=None,
                    )
                )

    # ── Leave Request actions (POL-005) ────────────────────────────────────
    elif action_type in {"leave_request", "leave"}:
        _attach_evidence("POL-005")
        raw_leave_type = payload.get("leave_type", "annual")
        leave_type_blank = "leave_type" in payload and (
            raw_leave_type is None or not str(raw_leave_type).strip()
        )
        leave_type = "" if leave_type_blank else normalize_text(raw_leave_type)
        days_val = payload.get("days")

        if days_val is None:
            needs_clarification = True
            error_code = "MISSING_LEAVE_DAYS"
            validation_messages.append("Missing 'days' for leave request evaluation.")
            days = None
        else:
            days, days_err = _parse_finite_float(
                days_val,
                field_name="days",
                min_value=0.0,
                max_value=366.0,
                allow_zero=False,
            )
            if days_err is not None or days is None:
                return _finalize_policy_response(
                    correlation_id=correlation_id,
                    params=params,
                    auth_res=auth_res,
                    status="failed",
                    summary="Invalid 'days' in leave request; expected a finite number in (0, 366].",
                    data={"error_code": "INVALID_LEAVE_DAYS"},
                    validation_messages=validation_messages + [days_err or "Invalid days value."],
                    evidence=evidence,
                    constraints=[],
                    approval_required=False,
                    error_code="INVALID_LEAVE_DAYS",
                )

        parsed_caller_bal: Optional[float] = None
        if payload.get("available_balance") is not None:
            parsed_caller_bal, bal_parse_err = _parse_finite_float(
                payload["available_balance"],
                field_name="available_balance",
                min_value=0.0,
                allow_zero=True,
            )
            if bal_parse_err is not None or parsed_caller_bal is None:
                return _finalize_policy_response(
                    correlation_id=correlation_id,
                    params=params,
                    auth_res=auth_res,
                    status="failed",
                    summary="Invalid 'available_balance' in leave request; expected a finite non-negative number.",
                    data={"error_code": "INVALID_LEAVE_BALANCE"},
                    validation_messages=validation_messages + [bal_parse_err or "Invalid available_balance."],
                    evidence=evidence,
                    constraints=[],
                    approval_required=False,
                    error_code="INVALID_LEAVE_BALANCE",
                )

        if leave_type_blank:
            needs_clarification = True
            error_code = error_code or "MISSING_LEAVE_TYPE"
            validation_messages.append("Blank 'leave_type' cannot be evaluated against POL-005.")
        elif leave_type != "annual":
            needs_clarification = True
            error_code = error_code or "UNRESOLVED_LEAVE_POLICY_RULE"
            validation_messages.append(
                f"Unresolved business policy rule for leave_type='{leave_type}': policies.csv (POL-005) "
                "only defines annual leave balance and manager approval requirements."
            )
            constraints.append(
                ConstraintEvaluation(
                    rule_id="POL-005",
                    rule_name="Leave Policy Coverage",
                    passed=False,
                    details=(
                        f"POL-005 covers annual leave only; approved policy rules for '{leave_type}' "
                        "leave are not defined in policies.csv."
                    ),
                    required_role=None,
                )
            )
        elif days is not None:
            balance: Optional[float] = None
            emp_raw = payload.get("employee_id")
            emp_id = str(emp_raw).strip() if isinstance(emp_raw, str) else ""
            if emp_id:
                balance, _emp_found, bal_err = _lookup_leave_balance(
                    emp_id, leave_type
                )
                if parsed_caller_bal is not None:
                    validation_messages.append(
                        "Caller-supplied 'available_balance' was ignored because 'employee_id' "
                        "is grounded against leave_balances.csv."
                    )
                if bal_err:
                    validation_messages.append(bal_err)

            if balance is not None:
                if days > balance:
                    hard_block = True
                    error_code = "INSUFFICIENT_LEAVE_BALANCE"
                    constraints.append(
                        ConstraintEvaluation(
                            rule_id="POL-005-BAL",
                            rule_name="Leave Balance Verification",
                            passed=False,
                            details=f"Requested {days:.1f} {leave_type} day(s) exceeds available balance ({balance:.1f}).",
                            required_role=None,
                        )
                    )
                else:
                    constraints.append(
                        ConstraintEvaluation(
                            rule_id="POL-005-BAL",
                            rule_name="Leave Balance Verification",
                            passed=True,
                            details=f"Requested {days:.1f} {leave_type} day(s) is within balance ({balance:.1f}).",
                            required_role=None,
                        )
                    )
            elif not emp_id and params.allow_what_if_simulation and parsed_caller_bal is not None:
                extra_data["non_authoritative_simulation"] = True
                extra_data["simulated_available_balance"] = parsed_caller_bal
                extra_audit_meta["non_authoritative_simulation"] = True
                if days > parsed_caller_bal:
                    hard_block = True
                    error_code = "INSUFFICIENT_LEAVE_BALANCE"
                    constraints.append(
                        ConstraintEvaluation(
                            rule_id="POL-005-BAL",
                            rule_name="Leave Balance Verification (Simulation)",
                            passed=False,
                            details=(
                                f"Non-authoritative simulation: requested {days:.1f} {leave_type} day(s) "
                                f"exceeds caller-supplied balance ({parsed_caller_bal:.1f})."
                            ),
                            required_role=None,
                        )
                    )
                else:
                    simulation_review_required = True
                    error_code = error_code or "SIMULATION_MODE_NON_AUTHORITATIVE"
                    validation_messages.append(
                        "Evaluated using caller-supplied 'available_balance' in explicit what-if simulation mode; "
                        "cannot produce an authoritative 'allowed' decision without 'employee_id' in leave_balances.csv."
                    )
                    constraints.append(
                        ConstraintEvaluation(
                            rule_id="POL-005-BAL",
                            rule_name="Leave Balance Verification (Simulation)",
                            passed=False,
                            details=(
                                f"Non-authoritative simulation: caller balance ({parsed_caller_bal:.1f}) covers "
                                f"{days:.1f} day(s), but authoritative compliance requires 'employee_id' from leave_balances.csv."
                            ),
                            required_role=None,
                        )
                    )
            else:
                needs_clarification = True
                error_code = error_code or "MISSING_LEAVE_BALANCE"
                if parsed_caller_bal is not None and not emp_id:
                    validation_messages.append(
                        "Caller-supplied 'available_balance' cannot substitute for authoritative 'employee_id' "
                        "lookup in leave_balances.csv (POL-005)."
                    )
                constraints.append(
                    ConstraintEvaluation(
                        rule_id="POL-005-BAL",
                        rule_name="Leave Balance Verification",
                        passed=False,
                        details="Authoritative employee_id in leave_balances.csv is required to verify leave balance (POL-005).",
                        required_role=None,
                    )
                )

            target_emp = emp_id or None
            has_hr_auth, hr_denial_reason = _has_verified_approval_authority(
                "hr",
                auth_res,
                actor_profile,
                payload,
                target_employee_id=target_emp,
            )
            if payload.get("manager_approved") is True and not has_hr_auth:
                validation_messages.append(
                    "Self-reported 'manager_approved' flag is ignored; "
                    "verified manager AuthContext is required (POL-005)."
                )
            if has_hr_auth:
                constraints.append(
                    ConstraintEvaluation(
                        rule_id="POL-005-APP",
                        rule_name="Leave Manager Approval",
                        passed=True,
                        details="Verified manager approval present for annual leave request (POL-005).",
                        required_role="manager",
                    )
                )
            else:
                approval_required = True
                if auth_res.auth_verified and hr_denial_reason:
                    validation_messages.append(hr_denial_reason)
                constraints.append(
                    ConstraintEvaluation(
                        rule_id="POL-005-APP",
                        rule_name="Leave Manager Approval",
                        passed=False,
                        details="Annual leave requests require verified manager approval (POL-005).",
                        required_role="manager",
                    )
                )

    # ── Invoice Payment actions (POL-007) ──────────────────────────────────
    elif action_type in {"invoice_payment", "payment"}:
        _attach_evidence("POL-007")
        if payload.get("invoice_amount") is not None:
            _, inv_amt_err = _parse_finite_float(
                payload["invoice_amount"],
                field_name="invoice_amount",
                min_value=0.0,
                allow_zero=True,
            )
            if inv_amt_err is not None:
                return _finalize_policy_response(
                    correlation_id=correlation_id,
                    params=params,
                    auth_res=auth_res,
                    status="failed",
                    summary="Invalid 'invoice_amount' in action_payload; expected a finite non-negative number.",
                    data={"error_code": "INVALID_AMOUNT"},
                    validation_messages=validation_messages + [inv_amt_err],
                    evidence=evidence,
                    constraints=[],
                    approval_required=False,
                    error_code="INVALID_AMOUNT",
                )

        has_nonzero_variance = False
        if "amount_variance" in payload and payload["amount_variance"] is not None:
            parsed_variance, var_err = _parse_finite_float(
                payload["amount_variance"],
                field_name="amount_variance",
            )
            if var_err is not None or parsed_variance is None:
                return _finalize_policy_response(
                    correlation_id=correlation_id,
                    params=params,
                    auth_res=auth_res,
                    status="failed",
                    summary="Invalid 'amount_variance' in action_payload; expected a finite number.",
                    data={"error_code": "INVALID_AMOUNT_VARIANCE"},
                    validation_messages=validation_messages + [var_err or "Invalid amount_variance."],
                    evidence=evidence,
                    constraints=[],
                    approval_required=False,
                    error_code="INVALID_AMOUNT_VARIANCE",
                )
            has_nonzero_variance = parsed_variance != 0.0

        mismatch = bool(payload.get("has_amount_mismatch")) or has_nonzero_variance
        if mismatch:
            has_fin_auth, fin_denial_reason = _has_verified_approval_authority(
                "finance", auth_res, actor_profile, payload
            )
            reviewed = has_fin_auth and payload.get("mismatch_reviewed") is True
            review_record = {
                "actor_id": auth_res.actor_id,
                "action": "invoice_payment_mismatch_review",
                "correlation_id": correlation_id,
                "outcome": "reviewed_in_session" if reviewed else "blocked_unreviewed",
                "persistence": "session_assertion_not_persisted",
            }
            extra_data["finance_review"] = review_record
            extra_audit_meta["finance_review"] = review_record
            if payload.get("reviewed_by_finance") is True and not reviewed:
                validation_messages.append(
                    "Self-reported 'reviewed_by_finance' flag is ignored; "
                    "verified Finance Manager AuthContext and 'mismatch_reviewed=True' are required (POL-007)."
                )
            if not reviewed:
                hard_block = True
                error_code = "INVOICE_MISMATCH_UNREVIEWED"
                if auth_res.auth_verified and payload.get("mismatch_reviewed") is True and fin_denial_reason:
                    validation_messages.append(fin_denial_reason)
                constraints.append(
                    ConstraintEvaluation(
                        rule_id="POL-007",
                        rule_name="Invoice Reconciliation Policy",
                        passed=False,
                        details=(
                            "Invoice has an amount mismatch or discrepancy and must be "
                            "reviewed by an authorized Finance Manager before payment (POL-007)."
                        ),
                        required_role="Finance Manager",
                    )
                )
            else:
                validation_messages.append(
                    "POL-007 review recorded as a trusted Finance Manager session assertion "
                    "for this correlation_id (not persisted to a durable approval database)."
                )
                constraints.append(
                    ConstraintEvaluation(
                        rule_id="POL-007",
                        rule_name="Invoice Reconciliation Policy",
                        passed=True,
                        details=(
                            "Invoice amount mismatch reviewed via trusted session assertion "
                            "by verified Finance authority (not a durable DB approval record) (POL-007)."
                        ),
                        required_role="Finance Manager",
                    )
                )
        else:
            constraints.append(
                ConstraintEvaluation(
                    rule_id="POL-007",
                    rule_name="Invoice Reconciliation Policy",
                    passed=True,
                    details="Invoice has no unreviewed amount mismatch (POL-007).",
                    required_role=None,
                )
            )

    else:
        needs_clarification = True
        error_code = "MISSING_POLICY_RULE"
        validation_messages.append(
            f"No approved policy rule found in policies.csv for action_type '{action_type}'."
        )

    # ── Determine aggregate status (strict precedence) ─────────────────────
    if hard_block:
        status = "blocked"
        summary = (
            "POLICY VIOLATION: The proposed action violates one or more "
            "approved policy rules and is blocked."
        )
    elif needs_clarification:
        status = "clarification_required"
        summary = (
            "Additional evidence or policy context is required before compliance "
            "can be determined."
        )
    elif simulation_review_required:
        status = "needs_review"
        approval_required = True
        summary = (
            "Non-authoritative simulation evaluated against caller-supplied values; "
            "authoritative dataset IDs are required before execution."
        )
    elif approval_required:
        status = "pending_approval"
        summary = (
            "The proposed action requires managerial approval under approved "
            "SmartERP policy before proceeding."
        )
    else:
        status = "success"
        summary = "All evaluated SmartERP policy rules passed. Action is allowed."

    decision = (
        "blocked"
        if status == "blocked"
        else "clarification_required"
        if status == "clarification_required"
        else "what_if_simulation"
        if status == "needs_review"
        else "approval_required"
        if status == "pending_approval"
        else "allowed"
    )
    data_payload: dict[str, Any] = {
        "action_type": action_type,
        "decision": decision,
        "evaluated_rules": len(constraints),
    }
    data_payload.update(extra_data)

    audit_meta: dict[str, Any] = {
        "action_type": action_type,
        "decision": decision,
        "rule_ids": [c.rule_id for c in constraints],
    }
    audit_meta.update(extra_audit_meta)

    return _finalize_policy_response(
        correlation_id=correlation_id,
        params=params,
        auth_res=auth_res,
        status=status,
        summary=summary,
        data=data_payload,
        validation_messages=validation_messages,
        evidence=evidence,
        constraints=constraints,
        approval_required=approval_required,
        error_code=error_code,
        audit_metadata=audit_meta,
    )
