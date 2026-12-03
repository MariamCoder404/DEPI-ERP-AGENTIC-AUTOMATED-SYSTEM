"""
Milestone 1 — Thread-Safe Audit Logger
========================================
Provides a singleton in-memory audit sink with thread-safe writes and a
query-by-correlation-id helper used by tests and downstream services.

IMPORTANT LIMITATION:
    This implementation stores records **in memory** only. It is NOT persistent
    across process restarts. For production integration, inject a persistent
    ``AuditSink`` implementation backed by PostgreSQL / ``audit_events`` table.

Owner: Abdelrahman Rizk
"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from typing import Any, Optional, Protocol

from pydantic import BaseModel, Field


# Sensitive keys that must never be stored verbatim inside audit_metadata.
_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "secret",
    "password",
    "token",
    "api_key",
    "apikey",
    "private_key",
    "file_content_base64_or_text",
    "raw_content",
    "raw_text",
)


# ---------------------------------------------------------------------------
# Audit record schema & sink interface
# ---------------------------------------------------------------------------


class AuditRecord(BaseModel):
    """Single audit log entry produced by a tool execution."""

    correlation_id: str
    timestamp: str = Field(
        description="ISO-8601 UTC timestamp of the event."
    )
    tool_name: str
    caller_roles: list[str]
    actor_id: Optional[str] = Field(
        None, description="Authenticated actor identifier when available."
    )
    auth_verified: bool = Field(
        False,
        description="Whether caller identity/roles came from a verified auth context.",
    )
    status: str
    error_code: Optional[str] = Field(
        None, description="Machine-readable error code if execution failed or blocked."
    )
    summary: str
    audit_metadata: dict[str, Any] = Field(default_factory=dict)
    inputs_hash: str = Field(
        "", description="SHA-256 hex digest of the serialised inputs."
    )
    outputs_hash: str = Field(
        "", description="SHA-256 hex digest of the serialised outputs."
    )


class AuditSink(Protocol):
    """Persistence-neutral interface for recording and querying audit entries."""

    def log(
        self,
        *,
        correlation_id: str,
        tool_name: str,
        caller_roles: list[str],
        status: str,
        summary: str,
        inputs: Any = None,
        outputs: Any = None,
        audit_metadata: dict[str, Any] | None = None,
        actor_id: Optional[str] = None,
        auth_verified: bool = False,
        error_code: Optional[str] = None,
    ) -> AuditRecord:
        ...

    def get_records(
        self, correlation_id: Optional[str] = None
    ) -> list[AuditRecord]:
        ...


# ---------------------------------------------------------------------------
# Singleton thread-safe in-memory audit store
# ---------------------------------------------------------------------------


class AuditLogger:
    """
    In-memory, thread-safe audit store (non-persistent).

    Usage
    -----
    >>> logger = AuditLogger()
    >>> logger.log(...)
    >>> logger.get_records(correlation_id="abc-123")
    """

    _instance: Optional["AuditLogger"] = None
    _lock: threading.Lock = threading.Lock()

    def __new__(cls) -> "AuditLogger":
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._records: list[AuditRecord] = []
                cls._instance._store_lock = threading.Lock()
            return cls._instance

    # -- public API --------------------------------------------------------

    def log(
        self,
        *,
        correlation_id: str,
        tool_name: str,
        caller_roles: list[str],
        status: str,
        summary: str,
        inputs: Any = None,
        outputs: Any = None,
        audit_metadata: dict[str, Any] | None = None,
        actor_id: Optional[str] = None,
        auth_verified: bool = False,
        error_code: Optional[str] = None,
    ) -> AuditRecord:
        """Append an audit record and return it."""
        sanitized_meta = _sanitize_metadata(audit_metadata or {})
        record = AuditRecord(
            correlation_id=correlation_id,
            timestamp=datetime.now(timezone.utc).isoformat(),
            tool_name=tool_name,
            caller_roles=list(caller_roles),
            actor_id=actor_id,
            auth_verified=auth_verified,
            status=status,
            error_code=error_code,
            summary=summary,
            audit_metadata=sanitized_meta,
            inputs_hash=_deterministic_hash(inputs),
            outputs_hash=_deterministic_hash(outputs),
        )
        with self._store_lock:
            self._records.append(record)
        return record

    def get_records(
        self, correlation_id: Optional[str] = None
    ) -> list[AuditRecord]:
        """Return audit records, optionally filtered by correlation_id."""
        with self._store_lock:
            if correlation_id is None:
                return list(self._records)
            return [
                r for r in self._records if r.correlation_id == correlation_id
            ]

    def clear(self) -> None:
        """Flush all records (mainly useful in tests)."""
        with self._store_lock:
            self._records.clear()


# ---------------------------------------------------------------------------
# Module-level convenience wrappers
# ---------------------------------------------------------------------------

_logger = AuditLogger()


def log_tool_execution(
    *,
    correlation_id: str,
    tool_name: str,
    caller_roles: list[str],
    status: str,
    summary: str,
    inputs: Any = None,
    outputs: Any = None,
    audit_metadata: dict[str, Any] | None = None,
    actor_id: Optional[str] = None,
    auth_verified: bool = False,
    error_code: Optional[str] = None,
) -> AuditRecord:
    """Module-level shortcut that delegates to the singleton in-memory logger."""
    return _logger.log(
        correlation_id=correlation_id,
        tool_name=tool_name,
        caller_roles=caller_roles,
        status=status,
        summary=summary,
        inputs=inputs,
        outputs=outputs,
        audit_metadata=audit_metadata,
        actor_id=actor_id,
        auth_verified=auth_verified,
        error_code=error_code,
    )


def get_audit_records(
    correlation_id: Optional[str] = None,
) -> list[AuditRecord]:
    """Module-level shortcut to query audit records."""
    return _logger.get_records(correlation_id=correlation_id)


def clear_audit_records() -> None:
    """Module-level shortcut to flush audit store (test utility)."""
    _logger.clear()


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _sanitize_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """Redact sensitive keys or raw document payloads from audit metadata."""
    cleaned: dict[str, Any] = {}
    for key, val in metadata.items():
        lower_key = str(key).lower()
        if any(token in lower_key for token in _SENSITIVE_KEY_TOKENS):
            cleaned[key] = "[REDACTED]"
        elif isinstance(val, dict):
            cleaned[key] = _sanitize_metadata(val)
        else:
            cleaned[key] = val
    return cleaned


def _deterministic_hash(obj: Any) -> str:
    """Return a stable SHA-256 hex digest of *obj*'s JSON representation."""
    if obj is None:
        return ""
    try:
        serialised = json.dumps(obj, sort_keys=True, default=str)
    except (TypeError, ValueError):
        serialised = str(obj)
    return hashlib.sha256(serialised.encode("utf-8")).hexdigest()
