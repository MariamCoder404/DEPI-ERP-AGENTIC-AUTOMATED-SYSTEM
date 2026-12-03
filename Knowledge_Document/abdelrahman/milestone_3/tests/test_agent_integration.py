"""Integration tests verifying build_app(), Orchestrator routing, and stub preservation."""

from __future__ import annotations

from shared.agent_support.agents import EmployeeManagementAgent, StubAgent, build_app
from shared.hr_support.hr.core import CallerContext

from abdelrahman.milestone_3.knowledge_agent import KnowledgeDocumentAgent


def test_build_app_registers_real_knowledge_document_agent_and_keeps_others(tmp_path, monkeypatch):
    monkeypatch.setenv("SMARTERP_AUDIT_DB", str(tmp_path / "integration_audit.db"))
    app = build_app(use_llm=False)
    agents = app.orchestrator.agents

    assert len(agents) == 7
    assert isinstance(agents["knowledge_document"], KnowledgeDocumentAgent)
    assert isinstance(agents["employee_management"], EmployeeManagementAgent)

    for stub_name in ("inventory", "procurement", "finance", "sales", "analytics"):
        assert isinstance(agents[stub_name], StubAgent)


def test_orchestrator_routes_policy_query_to_real_agent(tmp_path, monkeypatch):
    monkeypatch.setenv("SMARTERP_AUDIT_DB", str(tmp_path / "integration_audit.db"))
    app = build_app(use_llm=False)
    ctx = CallerContext(user_id="EMP-001", role="employee", department_id="DPT-01")
    res = app.orchestrator.handle({"task": "what does our travel policy say"}, ctx)
    assert res.agent == "knowledge_document"
    assert res.metadata["routing"]["agent"] == "knowledge_document"
    assert res.data is None or res.data.get("stub") is not True


def test_orchestrator_hr_agent_still_works(tmp_path, monkeypatch):
    monkeypatch.setenv("SMARTERP_AUDIT_DB", str(tmp_path / "integration_audit.db"))
    app = build_app(use_llm=False)
    ctx = CallerContext(user_id="EMP-005", role="manager", department_id="DPT-05")
    res = app.orchestrator.handle({"task": "show employee EMP-001"}, ctx)
    assert res.agent == "employee_management"
    assert res.status == "success"
