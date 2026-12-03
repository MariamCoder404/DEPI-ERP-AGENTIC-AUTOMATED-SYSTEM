"""
Fail-Closed Context Bridge (Milestone 3)
========================================
Bridges ``shared.hr_support.hr.core.CallerContext`` to ``AuthContext`` without ever
fabricating ``verified=True`` or trusting caller-supplied role/auth claims.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional, Protocol, runtime_checkable

from shared.hr_support.hr.core import CallerContext

from abdelrahman.milestone_1.schemas.m1_schemas import AuthContext
from abdelrahman.milestone_1.utils.auth_helpers import lookup_employee_profile

FORBIDDEN_AUTH_OVERRIDE_KEYS = frozenset(
    {"auth_context", "caller_roles", "verified", "auth_source"}
)
UNVERIFIED_CALLER_ROLE_PLACEHOLDER = "unverified_caller"


@runtime_checkable
class TrustedAuthProvider(Protocol):
    """Server-side authentication provider interface (e.g. JWT middleware)."""

    def authenticate(
        self,
        caller: CallerContext,
        auth_evidence: Optional[dict[str, Any]] = None,
    ) -> AuthContext:
        """Return an ``AuthContext`` from verified server-side credentials."""


class FailClosedAuthProvider:
    """
    Default authentication provider when no trusted JWT/gateway middleware is wired.

    Always returns ``AuthContext(verified=False)`` so privileged operations fail closed.
    """

    def authenticate(
        self,
        caller: CallerContext,
        auth_evidence: Optional[dict[str, Any]] = None,
    ) -> AuthContext:
        return AuthContext(
            actor_id=caller.user_id,
            roles=[],
            verified=False,
            auth_source="unverified_caller_context",
        )


@dataclass(frozen=True)
class BridgeResolution:
    """Result of bridging a ``CallerContext`` into M1/M2 tool auth inputs."""

    allowed: bool
    auth_verified: bool
    auth_context: Optional[AuthContext]
    trusted_roles: list[str]
    tool_caller_roles: list[str]
    actor_id: Optional[str]
    correlation_id: str
    error_code: Optional[str] = None
    reason: str = ""
    warnings: list[str] = field(default_factory=list)


class ContextBridge:
    """
    Fail-closed bridge between ``CallerContext`` and M1/M2 ``AuthContext``.

    Security invariants:
      - Never constructs ``AuthContext(verified=True)`` from ``CallerContext``.
      - Never copies ``CallerContext.role`` or ``department_id`` into trusted roles.
      - Rejects ``request.params`` / ``tool_args`` containing auth override keys.
      - Cross-checks verified ``actor_id`` against ``employees.csv`` active status.
    """

    def __init__(self, auth_provider: Optional[TrustedAuthProvider] = None) -> None:
        self._auth_provider: TrustedAuthProvider = (
            auth_provider if auth_provider is not None else FailClosedAuthProvider()
        )
        self._has_trusted_provider = auth_provider is not None

    @property
    def has_trusted_provider(self) -> bool:
        return self._has_trusted_provider

    @staticmethod
    def find_forbidden_auth_overrides(
        params: dict[str, Any],
        tool_args: dict[str, Any],
    ) -> list[str]:
        """Return any forbidden auth/role keys supplied in request parameters."""
        found: list[str] = []
        for key in sorted(FORBIDDEN_AUTH_OVERRIDE_KEYS):
            if key in params or key in tool_args:
                found.append(key)
        return found

    def resolve(
        self,
        caller: CallerContext,
        auth_evidence: Optional[dict[str, Any]] = None,
    ) -> BridgeResolution:
        """
        Resolve ``caller`` via the configured ``TrustedAuthProvider``.

        When no trusted provider is configured, returns ``auth_context=None`` and
        ``trusted_roles=[]`` so M1/M2 tools permit only their safe unauthenticated
        read-only paths and block all privileged/restricted operations.
        """
        if not self._has_trusted_provider:
            return BridgeResolution(
                allowed=True,
                auth_verified=False,
                auth_context=None,
                trusted_roles=[],
                tool_caller_roles=[UNVERIFIED_CALLER_ROLE_PLACEHOLDER],
                actor_id=caller.user_id,
                correlation_id=caller.correlation_id,
                warnings=[
                    "No trusted authentication provider configured; running in fail-closed unauthenticated mode."
                ],
            )

        auth_ctx = self._auth_provider.authenticate(caller, auth_evidence)
        if not isinstance(auth_ctx, AuthContext) or not auth_ctx.verified:
            return BridgeResolution(
                allowed=False,
                auth_verified=False,
                auth_context=None,
                trusted_roles=[],
                tool_caller_roles=[UNVERIFIED_CALLER_ROLE_PLACEHOLDER],
                actor_id=caller.user_id,
                correlation_id=caller.correlation_id,
                error_code="UNVERIFIED_CALLER",
                reason="Trusted authentication provider did not verify caller identity.",
            )

        if not auth_ctx.actor_id or auth_ctx.actor_id.strip().upper() != caller.user_id.strip().upper():
            return BridgeResolution(
                allowed=False,
                auth_verified=False,
                auth_context=None,
                trusted_roles=[],
                tool_caller_roles=[UNVERIFIED_CALLER_ROLE_PLACEHOLDER],
                actor_id=caller.user_id,
                correlation_id=caller.correlation_id,
                error_code="IDENTITY_MISMATCH",
                reason="Authenticated actor_id does not match CallerContext.user_id.",
            )

        profile = lookup_employee_profile(auth_ctx.actor_id)
        if profile is None or not profile["active"]:
            return BridgeResolution(
                allowed=False,
                auth_verified=False,
                auth_context=None,
                trusted_roles=[],
                tool_caller_roles=[UNVERIFIED_CALLER_ROLE_PLACEHOLDER],
                actor_id=auth_ctx.actor_id,
                correlation_id=caller.correlation_id,
                error_code="INACTIVE_ACTOR",
                reason=f"Employee '{auth_ctx.actor_id}' is missing or inactive in employees.csv.",
            )

        roles = [r.strip() for r in auth_ctx.roles if isinstance(r, str) and r.strip()]
        if not roles:
            return BridgeResolution(
                allowed=False,
                auth_verified=False,
                auth_context=None,
                trusted_roles=[],
                tool_caller_roles=[UNVERIFIED_CALLER_ROLE_PLACEHOLDER],
                actor_id=auth_ctx.actor_id,
                correlation_id=caller.correlation_id,
                error_code="MISSING_RBAC_ROLES",
                reason="Verified AuthContext contains no usable RBAC roles.",
            )

        return BridgeResolution(
            allowed=True,
            auth_verified=True,
            auth_context=auth_ctx,
            trusted_roles=roles,
            tool_caller_roles=roles,
            actor_id=auth_ctx.actor_id,
            correlation_id=caller.correlation_id,
        )
