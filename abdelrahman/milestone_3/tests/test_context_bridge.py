"""Security and behavior tests for Milestone 3 ContextBridge."""

from __future__ import annotations

from shared.hr_support.hr.core import CallerContext

from abdelrahman.milestone_1.schemas.m1_schemas import AuthContext
from abdelrahman.milestone_3.context_bridge import (
    UNVERIFIED_CALLER_ROLE_PLACEHOLDER,
    ContextBridge,
    FailClosedAuthProvider,
)


class _VerifiedStubProvider:
    def __init__(self, auth_ctx: AuthContext) -> None:
        self._auth_ctx = auth_ctx

    def authenticate(self, caller: CallerContext, auth_evidence=None) -> AuthContext:
        return self._auth_ctx


def test_default_bridge_fails_closed_without_fabricating_verified_auth():
    bridge = ContextBridge()
    caller = CallerContext(
        user_id="EMP-005",
        role="manager",
        department_id="DPT-04",
        correlation_id="corr-test-1",
    )
    res = bridge.resolve(caller)
    assert res.allowed is True
    assert res.auth_verified is False
    assert res.auth_context is None
    assert res.trusted_roles == []
    assert res.tool_caller_roles == [UNVERIFIED_CALLER_ROLE_PLACEHOLDER]
    assert "manager" not in res.tool_caller_roles
    assert res.correlation_id == "corr-test-1"


def test_forbidden_auth_override_keys_detected():
    found = ContextBridge.find_forbidden_auth_overrides(
        {"tool": "retrieve_policy", "verified": True},
        {"auth_context": {"verified": True}, "caller_roles": ["CFO"]},
    )
    assert found == ["auth_context", "caller_roles", "verified"]


def test_trusted_provider_rejects_identity_mismatch():
    provider = _VerifiedStubProvider(
        AuthContext(
            actor_id="EMP-001",
            roles=["Finance Manager"],
            verified=True,
            auth_source="jwt_middleware",
        )
    )
    bridge = ContextBridge(auth_provider=provider)
    caller = CallerContext(user_id="EMP-005", role="manager", department_id="DPT-04")
    res = bridge.resolve(caller)
    assert res.allowed is False
    assert res.auth_verified is False
    assert res.error_code == "IDENTITY_MISMATCH"


def test_trusted_provider_rejects_unknown_employee_id():
    provider = _VerifiedStubProvider(
        AuthContext(
            actor_id="EMP-999",
            roles=["Finance Manager"],
            verified=True,
            auth_source="jwt_middleware",
        )
    )
    bridge = ContextBridge(auth_provider=provider)
    caller = CallerContext(user_id="EMP-999", role="manager", department_id="DPT-04")
    res = bridge.resolve(caller)
    assert res.allowed is False
    assert res.auth_verified is False
    assert res.error_code == "INACTIVE_ACTOR"


def test_trusted_provider_rejects_empty_roles():
    provider = _VerifiedStubProvider(
        AuthContext(
            actor_id="EMP-005",
            roles=[],
            verified=True,
            auth_source="jwt_middleware",
        )
    )
    bridge = ContextBridge(auth_provider=provider)
    caller = CallerContext(user_id="EMP-005", role="manager", department_id="DPT-05")
    res = bridge.resolve(caller)
    assert res.allowed is False
    assert res.error_code == "MISSING_RBAC_ROLES"


def test_trusted_provider_accepts_active_verified_employee():
    provider = _VerifiedStubProvider(
        AuthContext(
            actor_id="EMP-005",
            roles=["HR Manager"],
            verified=True,
            auth_source="jwt_middleware",
        )
    )
    bridge = ContextBridge(auth_provider=provider)
    caller = CallerContext(user_id="EMP-005", role="manager", department_id="DPT-05")
    res = bridge.resolve(caller)
    assert res.allowed is True
    assert res.auth_verified is True
    assert res.auth_context is not None and res.auth_context.verified is True
    assert res.trusted_roles == ["HR Manager"]


def test_explicit_fail_closed_auth_provider_returns_unverified():
    provider = FailClosedAuthProvider()
    caller = CallerContext(user_id="EMP-005", role="manager", department_id="DPT-04")
    auth_ctx = provider.authenticate(caller)
    assert auth_ctx.verified is False
    assert auth_ctx.roles == []
    assert auth_ctx.actor_id == "EMP-005"

    bridge = ContextBridge(auth_provider=provider)
    res = bridge.resolve(caller)
    assert res.allowed is False
    assert res.auth_verified is False
    assert res.error_code == "UNVERIFIED_CALLER"


def test_inactive_employee_rejected_by_context_bridge(monkeypatch):
    provider = _VerifiedStubProvider(
        AuthContext(
            actor_id="EMP-005",
            roles=["HR Manager"],
            verified=True,
            auth_source="jwt_middleware",
        )
    )
    monkeypatch.setattr(
        "abdelrahman.milestone_3.context_bridge.lookup_employee_profile",
        lambda actor_id: {
            "employee_id": "EMP-005",
            "department_id": "DPT-05",
            "department_domain": "hr",
            "role": "manager",
            "active": False,
        },
    )
    bridge = ContextBridge(auth_provider=provider)
    caller = CallerContext(user_id="EMP-005", role="manager", department_id="DPT-05")
    res = bridge.resolve(caller)
    assert res.allowed is False
    assert res.auth_verified is False
    assert res.error_code == "INACTIVE_ACTOR"
