"""
Persistent SQLite Audit Sink (Milestone 4.1)
============================================
Implements ``abdelrahman.milestone_1.utils.audit_logger.AuditSink`` backed by
SQLite with parameterized queries, explicit transactions, thread-safe writes,
metadata sanitization, and a documented fail-closed persistence policy.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from pydantic import BaseModel, Field
from shared.agent_support.agents.guardrails import redact

from abdelrahman.milestone_1.utils.audit_logger import (
    _SENSITIVE_KEY_TOKENS,
    AuditRecord,
    _deterministic_hash,
)

_EXTRA_SENSITIVE_TOKENS: tuple[str, ...] = (
    "authorization",
    "bearer",
    "credential",
    "document_content",
    "file_content",
    "password",
    "secret",
    "token",
)

_MAX_SUMMARY_CHARS = 1000


class AuditPersistenceError(RuntimeError):
    """Raised when durable audit persistence fails under fail-closed policy."""


class AuditTraceEvent(BaseModel):
    """Full lifecycle audit event persisted in SQLite."""

    event_id: str
    correlation_id: str
    sequence_no: int
    parent_event_id: Optional[str] = None
    event_type: str
    timestamp: str
    agent_name: str = ""
    tool_name: str = ""
    action: str = ""
    actor_id: Optional[str] = None
    auth_verified: bool = False
    caller_roles: list[str] = Field(default_factory=list)
    status: str
    error_code: Optional[str] = None
    summary: str = ""
    audit_metadata: dict[str, Any] = Field(default_factory=dict)
    inputs_hash: str = ""
    outputs_hash: str = ""


_ALL_SENSITIVE_TOKENS: tuple[str, ...] = _SENSITIVE_KEY_TOKENS + _EXTRA_SENSITIVE_TOKENS


def _deep_sanitize_value(value: Any) -> Any:
    """Recursively redact sensitive keys/tokens across dicts, lists, tuples, and strings."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, val in value.items():
            lower_key = str(key).lower()
            if any(tok in lower_key for tok in _ALL_SENSITIVE_TOKENS):
                cleaned[key] = "[REDACTED]"
            else:
                cleaned[key] = _deep_sanitize_value(val)
        return cleaned
    if isinstance(value, list):
        return [_deep_sanitize_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_deep_sanitize_value(item) for item in value)
    if isinstance(value, str):
        return redact(value)
    return value


def _deep_sanitize_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """Sanitize audit metadata recursively across dicts, lists, and tuples."""
    sanitized = _deep_sanitize_value(metadata)
    return sanitized if isinstance(sanitized, dict) else {}


class SQLiteAuditSink:
    """
    Thread-safe, persistent SQLite implementation of ``AuditSink``.

    Persistence failure policy:
      - ``fail_closed=True`` (default): raises ``AuditPersistenceError`` on any
        SQLite/I/O error so callers never silently succeed without an audit trail.
      - ``fail_closed=False``: callers may catch or inspect failures externally,
        though ``log()`` still raises ``AuditPersistenceError`` rather than
        silently returning a fake persisted record.
    """

    def __init__(self, db_path: str | Path, *, fail_closed: bool = True) -> None:
        if str(db_path).strip() == ":memory:":
            raise AuditPersistenceError("':memory:' is not supported by persistent SQLiteAuditSink.")
        self._db_path = Path(db_path).expanduser().resolve()
        self._fail_closed = fail_closed
        self._lock = threading.Lock()
        self._active_tx_conn: Optional[sqlite3.Connection] = None
        self._active_tx_thread_id: Optional[int] = None
        self._init_schema()

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def fail_closed(self) -> bool:
        return self._fail_closed

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self._db_path),
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        try:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock, closing(self._connect()) as conn:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS audit_events (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            event_id TEXT NOT NULL UNIQUE,
                            correlation_id TEXT NOT NULL,
                            sequence_no INTEGER NOT NULL DEFAULT 0,
                            parent_event_id TEXT,
                            event_type TEXT NOT NULL DEFAULT 'tool_execution',
                            timestamp TEXT NOT NULL,
                            agent_name TEXT NOT NULL DEFAULT '',
                            tool_name TEXT NOT NULL,
                            action TEXT NOT NULL DEFAULT '',
                            actor_id TEXT,
                            auth_verified INTEGER NOT NULL DEFAULT 0,
                            caller_roles_json TEXT NOT NULL DEFAULT '[]',
                            status TEXT NOT NULL,
                            error_code TEXT,
                            summary TEXT NOT NULL DEFAULT '',
                            audit_metadata_json TEXT NOT NULL DEFAULT '{}',
                            inputs_hash TEXT NOT NULL DEFAULT '',
                            outputs_hash TEXT NOT NULL DEFAULT ''
                        );
                        """
                    )
                    existing_cols = {
                        row["name"]
                        for row in conn.execute("PRAGMA table_info(audit_events)").fetchall()
                    }
                    if "sequence_no" not in existing_cols:
                        conn.execute(
                            "ALTER TABLE audit_events ADD COLUMN sequence_no INTEGER NOT NULL DEFAULT 0;"
                        )
                    if "parent_event_id" not in existing_cols:
                        conn.execute(
                            "ALTER TABLE audit_events ADD COLUMN parent_event_id TEXT;"
                        )
                    if "event_type" not in existing_cols:
                        conn.execute(
                            "ALTER TABLE audit_events ADD COLUMN event_type TEXT NOT NULL DEFAULT 'tool_execution';"
                        )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_audit_correlation_id ON audit_events(correlation_id);"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_audit_actor_id ON audit_events(actor_id);"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_audit_status ON audit_events(status);"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_events(timestamp);"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_audit_corr_seq ON audit_events(correlation_id, sequence_no);"
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_audit_event_type ON audit_events(event_type);"
                    )
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
        except (sqlite3.Error, OSError) as exc:
            raise AuditPersistenceError(
                f"Failed to initialize SQLite audit schema at '{self._db_path}': {exc}"
            ) from exc

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """
        Open a serialized ``BEGIN IMMEDIATE`` SQLite transaction.

        Lifecycle:
          lock acquired -> connection opened -> BEGIN IMMEDIATE -> yield ->
          COMMIT/ROLLBACK -> connection closed -> lock released.

        Nested transactions on the same thread/sink are rejected with
        ``AuditPersistenceError``.
        """
        current_tid = threading.get_ident()
        if self._active_tx_thread_id == current_tid:
            raise AuditPersistenceError("Nested transactions are not allowed on SQLiteAuditSink.")

        try:
            with self._lock, closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                self._active_tx_conn = conn
                self._active_tx_thread_id = current_tid
                try:
                    yield conn
                    conn.execute("COMMIT")
                except BaseException:
                    try:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise
                finally:
                    self._active_tx_conn = None
                    self._active_tx_thread_id = None
        except AuditPersistenceError:
            raise
        except (sqlite3.Error, OSError) as exc:
            raise AuditPersistenceError(
                f"SQLite audit transaction failed: {exc}"
            ) from exc

    def log_event_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        correlation_id: str,
        event_type: str,
        status: str,
        summary: str = "",
        parent_event_id: Optional[str] = None,
        agent_name: str = "",
        tool_name: str = "",
        action: str = "",
        actor_id: Optional[str] = None,
        auth_verified: bool = False,
        caller_roles: Optional[list[str]] = None,
        error_code: Optional[str] = None,
        audit_metadata: Optional[dict[str, Any]] = None,
        inputs: Any = None,
        outputs: Any = None,
    ) -> AuditTraceEvent:
        """
        Insert an audit event into ``audit_events`` using this sink's active transaction.

        Enforces strict connection ownership: rejects foreign connections,
        connections from other ``SQLiteAuditSink`` instances, manually opened
        transactions, closed connections, or connections outside ``self.transaction()``.
        """
        if not isinstance(conn, sqlite3.Connection):
            raise AuditPersistenceError("log_event_in_tx requires a sqlite3.Connection.")
        if self._active_tx_conn is not conn or self._active_tx_thread_id != threading.get_ident():
            raise AuditPersistenceError(
                "Supplied connection is not owned by this SQLiteAuditSink's active transaction."
            )
        try:
            in_tx = conn.in_transaction
        except sqlite3.Error as exc:
            raise AuditPersistenceError(
                f"Supplied SQLite connection is closed or invalid: {exc}"
            ) from exc
        if not in_tx:
            raise AuditPersistenceError(
                "log_event_in_tx requires an active transaction (call inside sink.transaction())."
            )

        sanitized_meta = _deep_sanitize_metadata(audit_metadata or {})
        if agent_name:
            sanitized_meta.setdefault("agent_name", agent_name)
        if action:
            sanitized_meta.setdefault("action", action)

        timestamp = datetime.now(timezone.utc).isoformat()
        event_id = f"EVT-{uuid.uuid4().hex[:12]}"
        safe_summary = redact(str(summary))[:_MAX_SUMMARY_CHARS]
        inputs_hash = _deterministic_hash(inputs)
        outputs_hash = _deterministic_hash(outputs)
        roles_list = list(caller_roles or [])
        verified_flag = bool(auth_verified)

        try:
            row = conn.execute(
                "SELECT COALESCE(MAX(sequence_no), 0) + 1 AS next_seq "
                "FROM audit_events WHERE correlation_id = ?",
                (correlation_id,),
            ).fetchone()
            seq_no = int(row["next_seq"]) if row else 1
            conn.execute(
                """
                INSERT INTO audit_events (
                    event_id, correlation_id, sequence_no, parent_event_id,
                    event_type, timestamp, agent_name, tool_name, action,
                    actor_id, auth_verified, caller_roles_json, status,
                    error_code, summary, audit_metadata_json,
                    inputs_hash, outputs_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    correlation_id,
                    seq_no,
                    parent_event_id,
                    event_type,
                    timestamp,
                    agent_name,
                    tool_name,
                    action,
                    actor_id,
                    1 if verified_flag else 0,
                    json.dumps(roles_list),
                    status,
                    error_code,
                    safe_summary,
                    json.dumps(sanitized_meta, default=str),
                    inputs_hash,
                    outputs_hash,
                ),
            )
        except (sqlite3.Error, TypeError, ValueError) as exc:
            raise AuditPersistenceError(
                f"Failed to persist audit event '{event_type}' for '{tool_name}': {exc}"
            ) from exc

        return AuditTraceEvent(
            event_id=event_id,
            correlation_id=correlation_id,
            sequence_no=seq_no,
            parent_event_id=parent_event_id,
            event_type=event_type,
            timestamp=timestamp,
            agent_name=agent_name,
            tool_name=tool_name,
            action=action,
            actor_id=actor_id,
            auth_verified=verified_flag,
            caller_roles=roles_list,
            status=status,
            error_code=error_code,
            summary=safe_summary,
            audit_metadata=sanitized_meta,
            inputs_hash=inputs_hash,
            outputs_hash=outputs_hash,
        )

    def log_event(
        self,
        *,
        correlation_id: str,
        event_type: str,
        status: str,
        summary: str = "",
        parent_event_id: Optional[str] = None,
        agent_name: str = "",
        tool_name: str = "",
        action: str = "",
        actor_id: Optional[str] = None,
        auth_verified: bool = False,
        caller_roles: Optional[list[str]] = None,
        error_code: Optional[str] = None,
        audit_metadata: Optional[dict[str, Any]] = None,
        inputs: Any = None,
        outputs: Any = None,
    ) -> AuditTraceEvent:
        """Persist a lifecycle audit event with atomic per-correlation sequence_no."""
        with self.transaction() as conn:
            return self.log_event_in_tx(
                conn,
                correlation_id=correlation_id,
                event_type=event_type,
                status=status,
                summary=summary,
                parent_event_id=parent_event_id,
                agent_name=agent_name,
                tool_name=tool_name,
                action=action,
                actor_id=actor_id,
                auth_verified=auth_verified,
                caller_roles=caller_roles,
                error_code=error_code,
                audit_metadata=audit_metadata,
                inputs=inputs,
                outputs=outputs,
            )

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
        agent_name: str = "",
        action: str = "",
    ) -> AuditRecord:
        """Persist an audit event in SQLite and return its ``AuditRecord`` (M4.1 API)."""
        ev = self.log_event(
            correlation_id=correlation_id,
            event_type="tool_execution",
            status=status,
            summary=summary,
            agent_name=agent_name,
            tool_name=tool_name,
            action=action,
            actor_id=actor_id,
            auth_verified=auth_verified,
            caller_roles=caller_roles,
            error_code=error_code,
            audit_metadata=audit_metadata,
            inputs=inputs,
            outputs=outputs,
        )
        return AuditRecord(
            correlation_id=ev.correlation_id,
            timestamp=ev.timestamp,
            tool_name=ev.tool_name,
            caller_roles=ev.caller_roles,
            actor_id=ev.actor_id,
            auth_verified=ev.auth_verified,
            status=ev.status,
            error_code=ev.error_code,
            summary=ev.summary,
            audit_metadata=ev.audit_metadata,
            inputs_hash=ev.inputs_hash,
            outputs_hash=ev.outputs_hash,
        )

    def get_trace(self, correlation_id: str) -> list[AuditTraceEvent]:
        """
        Return full ordered lifecycle trace for a correlation_id.

        Note: ``correlation_id`` is expected to be unique per request by
        application convention; reusing a ``correlation_id`` across multiple
        requests appends monotonically increasing ``sequence_no`` events to
        the same trace.
        """
        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    """
                    SELECT event_id, correlation_id, sequence_no, parent_event_id,
                           event_type, timestamp, agent_name, tool_name, action,
                           actor_id, auth_verified, caller_roles_json, status,
                           error_code, summary, audit_metadata_json,
                           inputs_hash, outputs_hash
                    FROM audit_events
                    WHERE correlation_id = ?
                    ORDER BY sequence_no ASC, id ASC
                    """,
                    (correlation_id,),
                ).fetchall()
        except (sqlite3.Error, OSError) as exc:
            raise AuditPersistenceError(
                f"Failed to query trace for correlation_id '{correlation_id}': {exc}"
            ) from exc

        return [
            AuditTraceEvent(
                event_id=row["event_id"],
                correlation_id=row["correlation_id"],
                sequence_no=int(row["sequence_no"]),
                parent_event_id=row["parent_event_id"],
                event_type=row["event_type"],
                timestamp=row["timestamp"],
                agent_name=row["agent_name"],
                tool_name=row["tool_name"],
                action=row["action"],
                actor_id=row["actor_id"],
                auth_verified=bool(row["auth_verified"]),
                caller_roles=json.loads(row["caller_roles_json"]),
                status=row["status"],
                error_code=row["error_code"],
                summary=row["summary"],
                audit_metadata=json.loads(row["audit_metadata_json"]),
                inputs_hash=row["inputs_hash"],
                outputs_hash=row["outputs_hash"],
            )
            for row in rows
        ]

    def get_records(
        self,
        correlation_id: Optional[str] = None,
    ) -> list[AuditRecord]:
        """Return persisted ``AuditRecord`` entries, optionally filtered by correlation_id."""
        return self.query_records(correlation_id=correlation_id, limit=None)

    def query_records(
        self,
        *,
        correlation_id: Optional[str] = None,
        actor_id: Optional[str] = None,
        agent_name: Optional[str] = None,
        tool_name: Optional[str] = None,
        action: Optional[str] = None,
        status: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        limit: Optional[int] = 100,
    ) -> list[AuditRecord]:
        """Query persisted audit events using parameterized SQL filters."""
        clauses: list[str] = []
        params: list[Any] = []

        if correlation_id is not None:
            clauses.append("correlation_id = ?")
            params.append(correlation_id)
        if actor_id is not None:
            clauses.append("actor_id = ?")
            params.append(actor_id)
        if agent_name is not None:
            clauses.append("agent_name = ?")
            params.append(agent_name)
        if tool_name is not None:
            clauses.append("tool_name = ?")
            params.append(tool_name)
        if action is not None:
            clauses.append("action = ?")
            params.append(action)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if start_time is not None:
            clauses.append("timestamp >= ?")
            params.append(start_time)
        if end_time is not None:
            clauses.append("timestamp <= ?")
            params.append(end_time)

        sql = (
            "SELECT correlation_id, timestamp, tool_name, caller_roles_json, "
            "actor_id, auth_verified, status, error_code, summary, "
            "audit_metadata_json, inputs_hash, outputs_hash "
            "FROM audit_events"
        )
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id ASC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))

        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(sql, tuple(params)).fetchall()
        except (sqlite3.Error, OSError) as exc:
            raise AuditPersistenceError(
                f"Failed to query SQLite audit events: {exc}"
            ) from exc

        return [
            AuditRecord(
                correlation_id=row["correlation_id"],
                timestamp=row["timestamp"],
                tool_name=row["tool_name"],
                caller_roles=json.loads(row["caller_roles_json"]),
                actor_id=row["actor_id"],
                auth_verified=bool(row["auth_verified"]),
                status=row["status"],
                error_code=row["error_code"],
                summary=row["summary"],
                audit_metadata=json.loads(row["audit_metadata_json"]),
                inputs_hash=row["inputs_hash"],
                outputs_hash=row["outputs_hash"],
            )
            for row in rows
        ]
