"""Tests for Milestone 4.1 Persistent SQLite Audit Sink."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from shared.agent_support.agents.contracts import AgentRequest
from shared.hr_support.hr.core import CallerContext

from abdelrahman.milestone_3.knowledge_agent import KnowledgeDocumentAgent
from abdelrahman.milestone_4.sqlite_audit_sink import (
    AuditPersistenceError,
    SQLiteAuditSink,
)


def test_persist_and_survive_reinitialization(tmp_path):
    db_file = tmp_path / "audit.db"
    sink1 = SQLiteAuditSink(db_file)
    rec = sink1.log(
        correlation_id="corr-persist-1",
        tool_name="retrieve_policy",
        caller_roles=["unverified_caller"],
        actor_id="EMP-001",
        auth_verified=False,
        status="success",
        summary="Retrieved policy POL-001.",
        agent_name="knowledge_document",
        action="read",
    )
    assert rec.correlation_id == "corr-persist-1"
    assert rec.auth_verified is False

    # Reinitialize a brand-new sink pointing at the same SQLite file
    sink2 = SQLiteAuditSink(db_file)
    loaded = sink2.get_records(correlation_id="corr-persist-1")
    assert len(loaded) == 1
    assert loaded[0].actor_id == "EMP-001"
    assert loaded[0].auth_verified is False
    assert loaded[0].tool_name == "retrieve_policy"
    assert loaded[0].status == "success"


def test_filtering_by_actor_action_status_and_time_range(tmp_path):
    sink = SQLiteAuditSink(tmp_path / "audit_filter.db")
    r1 = sink.log(
        correlation_id="corr-f1",
        tool_name="retrieve_policy",
        caller_roles=[],
        actor_id="EMP-001",
        status="success",
        summary="ok",
        agent_name="knowledge_document",
        action="read",
    )
    r2 = sink.log(
        correlation_id="corr-f2",
        tool_name="reconcile_supplier_invoice",
        caller_roles=[],
        actor_id="EMP-005",
        status="blocked",
        error_code="MISSING_AUTH_CONTEXT",
        summary="blocked",
        agent_name="knowledge_document",
        action="reconcile",
    )

    assert len(sink.query_records(actor_id="EMP-005")) == 1
    assert len(sink.query_records(status="blocked")) == 1
    assert len(sink.query_records(action="read")) == 1
    assert len(sink.query_records(agent_name="knowledge_document")) == 2
    assert len(sink.query_records(start_time=r2.timestamp)) == 1
    assert len(sink.query_records(end_time=r1.timestamp)) == 1


def test_concurrent_writes_succeed_without_data_loss(tmp_path):
    db_file = tmp_path / "audit_concurrent.db"
    sink = SQLiteAuditSink(db_file)

    def _write(idx: int) -> None:
        sink.log(
            correlation_id=f"corr-c-{idx}",
            tool_name="detect_duplicates",
            caller_roles=[],
            actor_id="EMP-002",
            status="success",
            summary=f"event {idx}",
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_write, range(40)))

    all_records = sink.get_records()
    assert len(all_records) == 40
    assert len({r.correlation_id for r in all_records}) == 40


def test_sql_parameterization_handles_unusual_and_injection_strings(tmp_path):
    sink = SQLiteAuditSink(tmp_path / "audit_sqli.db")
    tricky = "'; DROP TABLE audit_events; -- سياسة"
    sink.log(
        correlation_id=tricky,
        tool_name="retrieve_policy",
        caller_roles=[],
        actor_id=tricky,
        status="error",
        error_code="TEST_SQLI",
        summary=tricky,
    )
    rows = sink.get_records(correlation_id=tricky)
    assert len(rows) == 1
    assert rows[0].summary == tricky
    assert rows[0].actor_id == tricky


def test_sensitive_fields_and_raw_payloads_are_not_stored_verbatim(tmp_path):
    sink = SQLiteAuditSink(tmp_path / "audit_sanitize.db")
    raw_doc = "CONFIDENTIAL INVOICE BODY 99999"
    sink.log(
        correlation_id="corr-sec-1",
        tool_name="extract_document_data",
        caller_roles=[],
        status="error",
        summary="blocked due to Bearer abcdefghijklmnopqrstuvwx and sk-1234567890abcdefghij",
        inputs={"file_content_base64_or_text": raw_doc, "api_key": "sk-secret123456"},
        outputs={"token": "Bearer abcdef"},
        audit_metadata={
            "api_key": "sk-secret123456",
            "authorization": "Bearer xyz",
            "file_content_base64_or_text": raw_doc,
            "nested": {"password": "hunter2", "safe": "ok"},
            "nested_list": [{"token": "tok-123", "ok": "val"}],
            "nested_tuple": ({"secret": "s1"}, "Bearer abcdefghijklmnopqrstuvwx"),
        },
    )
    rec = sink.get_records(correlation_id="corr-sec-1")[0]
    assert rec.audit_metadata["api_key"] == "[REDACTED]"
    assert rec.audit_metadata["authorization"] == "[REDACTED]"
    assert rec.audit_metadata["file_content_base64_or_text"] == "[REDACTED]"
    assert rec.audit_metadata["nested"]["password"] == "[REDACTED]"
    assert rec.audit_metadata["nested"]["safe"] == "ok"
    assert rec.audit_metadata["nested_list"][0]["token"] == "[REDACTED]"
    assert rec.audit_metadata["nested_list"][0]["ok"] == "val"
    assert rec.audit_metadata["nested_tuple"][0]["secret"] == "[REDACTED]"
    assert "[REDACTED]" in rec.audit_metadata["nested_tuple"][1]
    assert "sk-1234567890abcdefghij" not in rec.summary
    assert "abcdefghijklmnopqrstuvwx" not in rec.summary
    assert "[REDACTED]" in rec.summary
    assert len(rec.inputs_hash) == 64
    assert len(rec.outputs_hash) == 64
    assert raw_doc not in str(rec.model_dump())


def test_knowledge_agent_persists_security_events_and_fails_closed_on_sink_error(tmp_path):
    sink = SQLiteAuditSink(tmp_path / "agent_audit.db")
    agent = KnowledgeDocumentAgent(audit_sink=sink, audit_fail_closed=True)
    ctx = CallerContext(
        user_id="EMP-001",
        role="employee",
        department_id="DPT-01",
        correlation_id="corr-agent-sec-1",
    )
    res = agent.run(
        AgentRequest(
            task="extract doc",
            params={
                "tool": "extract_document_data",
                "tool_args": {
                    "file_name": "a.txt",
                    "file_content_base64_or_text": "secret",
                    "expected_doc_type": "invoice",
                },
            },
        ),
        ctx,
    )
    assert res.status == "error"
    assert res.error_code == "UNVERIFIED_CALLER"

    events = sink.get_records(correlation_id="corr-agent-sec-1")
    assert len(events) == 1
    assert events[0].tool_name == "agent:extract_document_data"
    assert events[0].error_code == "UNVERIFIED_CALLER"
    assert events[0].auth_verified is False

    # Fail-closed when sink raises AuditPersistenceError
    class _BrokenSink:
        def log(self, **kwargs):
            raise AuditPersistenceError("disk full")

        def get_records(self, correlation_id=None):
            return []

    agent_broken_fc = KnowledgeDocumentAgent(audit_sink=_BrokenSink(), audit_fail_closed=True)
    res_fc = agent_broken_fc.run(
        AgentRequest(
            task="get policy",
            params={"tool": "retrieve_policy", "tool_args": {"query": "leave", "domain": "hr"}},
        ),
        ctx,
    )
    assert res_fc.status == "error"
    assert res_fc.error_code == "AUDIT_PERSISTENCE_FAILED"

    # Non-fail-closed surfaces warning instead of failing silently
    agent_broken_warn = KnowledgeDocumentAgent(audit_sink=_BrokenSink(), audit_fail_closed=False)
    res_warn = agent_broken_warn.run(
        AgentRequest(
            task="get policy",
            params={"tool": "retrieve_policy", "tool_args": {"query": "leave", "domain": "hr"}},
        ),
        ctx,
    )
    assert any("Audit persistence warning:" in w for w in res_warn.warnings)


def test_audit_persists_final_output_guarded_result(tmp_path):
    from abdelrahman.milestone_1.schemas.m1_schemas import ToolStandardResponse
    from abdelrahman.milestone_3 import knowledge_agent as ka_mod

    sink = SQLiteAuditSink(tmp_path / "guarded_audit.db")
    agent = KnowledgeDocumentAgent(audit_sink=sink)
    orig_entry = ka_mod.ALLOWED_TOOLS["retrieve_policy"]
    ka_mod.ALLOWED_TOOLS["retrieve_policy"] = (
        orig_entry[0],
        lambda _p: ToolStandardResponse(
            status="success",
            summary="Leaked key sk-1234567890abcdefghij in summary",
            correlation_id=_p.correlation_id,
        ),
        orig_entry[2],
    )
    try:
        res = agent.run(
            AgentRequest(
                task="get policy",
                params={"tool": "retrieve_policy", "tool_args": {"query": "leave", "domain": "hr"}},
            ),
            CallerContext(user_id="EMP-001", role="employee", department_id="DPT-01", correlation_id="corr-guard-1"),
        )
    finally:
        ka_mod.ALLOWED_TOOLS["retrieve_policy"] = orig_entry

    assert "sk-1234567890abcdefghij" not in res.message
    rec = sink.get_records(correlation_id="corr-guard-1")[-1]
    assert rec.status == res.status
    assert "sk-1234567890abcdefghij" not in rec.summary
    assert "[REDACTED]" in rec.summary


def test_build_app_wires_sqlite_audit_sink_and_respects_env_and_cwd(tmp_path, monkeypatch):
    from shared.agent_support.agents.app import DEFAULT_AUDIT_DB_PATH, build_app, resolve_audit_db_path

    # Default path is stable regardless of current working directory
    p1 = resolve_audit_db_path()
    monkeypatch.chdir(tmp_path)
    p2 = resolve_audit_db_path()
    assert p1 == p2 == DEFAULT_AUDIT_DB_PATH

    # SMARTERP_AUDIT_DB overrides the default path
    custom_db = tmp_path / "nested_dir" / "custom_audit.db"
    monkeypatch.setenv("SMARTERP_AUDIT_DB", str(custom_db))
    app = build_app(use_llm=False)
    assert isinstance(app.audit_sink, SQLiteAuditSink)
    assert app.audit_sink.db_path == custom_db.resolve()
    assert app.orchestrator.agents["knowledge_document"]._audit_sink is app.audit_sink
    assert custom_db.exists()


def test_build_app_does_not_swallow_sqlite_init_failure(tmp_path, monkeypatch):
    from shared.agent_support.agents.app import build_app

    # Point SMARTERP_AUDIT_DB at a path whose parent is an existing regular file
    blocker_file = tmp_path / "not_a_dir"
    blocker_file.write_text("x", encoding="utf-8")
    monkeypatch.setenv("SMARTERP_AUDIT_DB", str(blocker_file / "audit.db"))
    with pytest.raises((OSError, AuditPersistenceError)):
        build_app(use_llm=False)

    monkeypatch.setenv("SMARTERP_AUDIT_DB", ":memory:")
    with pytest.raises(ValueError):
        build_app(use_llm=False)
