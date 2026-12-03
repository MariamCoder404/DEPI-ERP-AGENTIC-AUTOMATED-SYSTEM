"""
Shared Caller Identity Resolution Boundary
============================================
Centralizes ``AuthContext`` evaluation across Milestone 1 and Milestone 2 tools
so caller-supplied roles are never mistakenly treated as verified identity.

SECURITY BOUNDARY:
    ``AuthContext(verified=True)`` must only be constructed by trusted upstream
    middleware (e.g. FastAPI JWT verification).

    Configuration flag ``SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES``:
      - Accepted truthy values: ``"1"``, ``"true"``, ``"yes"`` (case-insensitive).
      - Accepted falsy/unset values: ``""``, ``"0"``, ``"false"``, ``"no"``.
      - Any other non-empty value fails closed (treated as ``False``) with an
        explicit configuration warning.
      - Exact effect: ONLY enables unverified ``caller_roles`` fallback for
        non-privileged legacy read compatibility in ``retrieve_policy`` (excluding
        generic ``manager``/``approver`` elevation). It MUST NEVER authorize
        privileged approvals, satisfy policy review gates, or grant access to
        restricted Milestone 2 datasets or operations.

Owner: Abdelrahman Rizk
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Literal, Optional

from abdelrahman.milestone_1.schemas.m1_schemas import AuthContext
from abdelrahman.milestone_1.utils.dataset_loader import load_dataset_records, normalize_text

DEPT_ID_TO_DOMAIN: dict[str, str] = {
    "DPT-01": "sales",
    "DPT-02": "procurement",
    "DPT-03": "inventory",
    "DPT-04": "finance",
    "DPT-05": "hr",
    "DPT-06": "operations",
}


def lookup_employee_profile(actor_id: Optional[str]) -> Optional[dict[str, Any]]:
    """Resolve an employee profile from ``employees.csv`` if *actor_id* is present."""
    if not actor_id or not str(actor_id).strip():
        return None
    target = str(actor_id).strip().upper()
    for row in load_dataset_records("employees"):
        if row.get("employee_id", "").strip().upper() == target:
            dept_id = row.get("department_id", "").strip().upper()
            return {
                "employee_id": target,
                "department_id": dept_id,
                "department_domain": DEPT_ID_TO_DOMAIN.get(dept_id, ""),
                "role": normalize_text(row.get("role", "")),
                "active": normalize_text(row.get("active", "")) == "true",
            }
    return None

_DEV_ALLOW_UNVERIFIED_ENV = "SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES"

AuthStateLiteral = Literal[
    "verified",
    "missing_auth_context",
    "unverified_auth_context",
    "verified_empty_roles",
]


@dataclass(frozen=True)
class AuthResolution:
    """Structured authentication & RBAC resolution result."""

    allowed: bool
    auth_state: AuthStateLiteral
    effective_roles: list[str]
    trusted_roles: list[str]
    actor_id: Optional[str]
    auth_verified: bool
    error_code: Optional[str]
    warnings: list[str]


_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes"})
_FALSY_ENV_VALUES = frozenset({"", "0", "false", "no"})


def get_dev_unverified_caller_roles_state() -> tuple[bool, Optional[str]]:
    """
    Parse ``SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES`` strictly and fail closed.

    Only explicit truthy values (``1``, ``true``, ``yes``) enable dev
    unverified ``caller_roles`` fallback for non-privileged read compatibility.
    Never grants approvals, restricted datasets, or restricted M2 mutations.
    Unrecognized non-empty strings fail closed (``False``) with a warning.
    """
    raw = os.getenv(_DEV_ALLOW_UNVERIFIED_ENV, "").strip().lower()
    if raw in _TRUTHY_ENV_VALUES:
        return True, None
    if raw in _FALSY_ENV_VALUES:
        return False, None
    return (
        False,
        f"Unrecognized {_DEV_ALLOW_UNVERIFIED_ENV} value {raw!r}; failing closed with unverified caller_roles disabled.",
    )


def is_dev_unverified_caller_roles_enabled() -> bool:
    """
    Trusted application-level toggle controlling whether unverified
    ``caller_roles`` fallback is allowed for non-privileged read compatibility.

    Defaults to ``False`` (fail-safe). Must never be controlled by caller input.
    """
    enabled, _warning = get_dev_unverified_caller_roles_state()
    return enabled


def resolve_identity_context(
    caller_roles: list[str],
    auth_context: Optional[AuthContext],
    *,
    allow_unverified_fallback: bool = True,
) -> AuthResolution:
    """
    Resolve caller identity and distinguish explicitly between:
      - ``verified``: trusted ``AuthContext(verified=True)`` with usable roles.
      - ``unverified_auth_context``: ``AuthContext(verified=False)`` -> blocked.
      - ``verified_empty_roles``: ``AuthContext(verified=True)`` with no roles -> blocked.
      - ``missing_auth_context``: ``auth_context is None`` -> ``trusted_roles=[]``;
        privileged approvals never trust ``caller_roles``.
    """
    if auth_context is not None:
        if not auth_context.verified:
            return AuthResolution(
                allowed=False,
                auth_state="unverified_auth_context",
                effective_roles=[],
                trusted_roles=[],
                actor_id=auth_context.actor_id,
                auth_verified=False,
                error_code="UNVERIFIED_AUTH_CONTEXT",
                warnings=[
                    "Rejected request: auth_context.verified is False. "
                    "Caller identity could not be verified."
                ],
            )
        roles = [r.strip() for r in auth_context.roles if r and r.strip()]
        if not roles:
            return AuthResolution(
                allowed=False,
                auth_state="verified_empty_roles",
                effective_roles=[],
                trusted_roles=[],
                actor_id=auth_context.actor_id,
                auth_verified=True,
                error_code="MISSING_RBAC_ROLES",
                warnings=[
                    "Rejected request: verified auth_context contains no usable RBAC roles."
                ],
            )
        return AuthResolution(
            allowed=True,
            auth_state="verified",
            effective_roles=roles,
            trusted_roles=roles,
            actor_id=auth_context.actor_id,
            auth_verified=True,
            error_code=None,
            warnings=[],
        )

    cleaned_claims = [r.strip() for r in caller_roles if isinstance(r, str) and r.strip()]
    _dev_compat, config_warning = get_dev_unverified_caller_roles_state()
    warnings_out: list[str] = []
    if config_warning:
        warnings_out.append(config_warning)

    if not allow_unverified_fallback:
        return AuthResolution(
            allowed=False,
            auth_state="missing_auth_context",
            effective_roles=[],
            trusted_roles=[],
            actor_id=None,
            auth_verified=False,
            error_code="MISSING_AUTH_CONTEXT",
            warnings=warnings_out
            + [
                "Rejected request: verified AuthContext is required for this restricted operation "
                "(dev unverified caller_roles compatibility never bypasses strict authorization)."
            ],
        )

    warning_msg = (
        "No trusted AuthContext provided; caller-supplied roles are unverified "
        "and cannot authorize privileged approvals or restricted access."
    )
    return AuthResolution(
        allowed=True,
        auth_state="missing_auth_context",
        effective_roles=cleaned_claims,
        trusted_roles=[],
        actor_id=None,
        auth_verified=False,
        error_code=None,
        warnings=warnings_out + [warning_msg],
    )


def resolve_caller_identity(
    caller_roles: list[str],
    auth_context: Optional[AuthContext],
) -> tuple[bool, list[str], Optional[str], bool, list[str]]:
    """
    Backward-compatible 5-tuple helper for Milestone 1 & Milestone 2 callers.

    Returns ``(allowed_to_proceed, effective_roles, actor_id, auth_verified, warnings)``.
    Prefer ``resolve_identity_context`` for policy/authorization decisions so
    ``trusted_roles`` and ``auth_state`` are enforced explicitly.
    """
    res = resolve_identity_context(
        caller_roles,
        auth_context,
        allow_unverified_fallback=True,
    )
    return (
        res.allowed,
        res.effective_roles,
        res.actor_id,
        res.auth_verified,
        res.warnings,
    )
