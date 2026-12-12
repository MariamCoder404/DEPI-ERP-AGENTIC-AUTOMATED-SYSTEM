"""Unit, contract, input-validation, and security tests for KnowledgeDocumentAgent."""

from __future__ import annotations

from shared.agent_support.agents.contract_check import verify_agent_contract
from shared.agent_support.agents.contracts import AgentRequest, StructuredResult
from shared.hr_support.hr.core import CallerContext

from abdelrahman.milestone_1.schemas.m1_schemas import AuthContext
from abdelrahman.milestone_3.knowledge_agent import KnowledgeDocumentAgent


class _StaticAuthProvider:
    def __init__(self, auth_ctx: AuthContext) -> None:
        self._auth_ctx = auth_ctx

    def authenticate(self, caller: CallerContext, auth_evidence=None) -> AuthContext:
        return self._auth_ctx


def _caller(
    user_id: str = "EMP-005",
    role: str = "manager",
    department_id: str = "DPT-04",
    correlation_id: str = "corr-kd-001",
) -> CallerContext:
    return CallerContext(
        user_id=user_id,
        role=role,
        department_id=department_id,
        correlation_id=correlation_id,
    )


def test_agent_passes_framework_contract_check():
    agent = KnowledgeDocumentAgent()
    problems = verify_agent_contract(agent, _caller())
    assert problems == []
    assert agent.name == "knowledge_document"


def test_all_six_tools_reachable_via_explicit_dispatch():
    provider = _StaticAuthProvider(
        AuthContext(
            actor_id="EMP-005",
            roles=["Finance Manager", "HR Manager", "Procurement Manager"],
            verified=True,
            auth_source="test_jwt",
        )
    )
    agent = KnowledgeDocumentAgent(auth_provider=provider)
    ctx = _caller()

    cases = [
        ("retrieve_policy", {"query": "annual leave", "domain": "hr"}),
        (
            "validate_policy_compliance",
            {"action_payload": {"action_type": "purchase_order", "amount": 1000}},
        ),
        (
            "extract_document_data",
            {
                "file_name": "inv.txt",
                "file_content_base64_or_text": "Invoice Number: INV-999\nTotal Amount: EGP 500.00",
                "expected_doc_type": "invoice",
            },
        ),
        ("reconcile_supplier_invoice", {"invoice_id": "INV-001"}),
        ("detect_duplicates", {"dataset_name": "suppliers", "match_fields": ["supplier_name"]}),
        (
            "match_records",
            {
                "source_record": {"supplier_name": "Nile Tech"},
                "dataset_name": "suppliers",
                "match_fields": ["supplier_name"],
            },
        ),
    ]
    for tool_name, tool_args in cases:
        res = agent.run(
            AgentRequest(
                task=f"run {tool_name}",
                params={"tool": tool_name, "tool_args": tool_args},
            ),
            ctx,
        )
        assert isinstance(res, StructuredResult)
        assert res.agent == "knowledge_document"
        assert res.correlation_id == ctx.correlation_id
        assert res.metadata["tool_name"] == tool_name


def test_unknown_tool_rejected():
    agent = KnowledgeDocumentAgent()
    res = agent.run(
        AgentRequest(task="run unknown", params={"tool": "drop_database"}),
        _caller(),
    )
    assert res.status == "error"
    assert res.error_code == "UNKNOWN_TOOL"


def test_missing_required_parameters_produces_clarification():
    agent = KnowledgeDocumentAgent()
    res = agent.run(
        AgentRequest(
            task="check policy",
            params={"tool": "retrieve_policy", "tool_args": {"query": "leave"}},
        ),
        _caller(),
    )
    assert res.status == "needs_clarification"
    assert res.error_code == "MISSING_PARAMETERS"


def test_extra_unexpected_fields_rejected():
    agent = KnowledgeDocumentAgent()
    res = agent.run(
        AgentRequest(
            task="check policy",
            params={
                "tool": "retrieve_policy",
                "tool_args": {"query": "leave", "domain": "hr", "hacked": 123},
            },
        ),
        _caller(),
    )
    assert res.status == "error"
    assert res.error_code == "VALIDATION_ERROR"


def test_user_supplied_auth_fields_rejected():
    agent = KnowledgeDocumentAgent()
    for key in ("auth_context", "caller_roles", "verified", "auth_source"):
        res = agent.run(
            AgentRequest(
                task="check policy",
                params={
                    "tool": "retrieve_policy",
                    "tool_args": {"query": "leave", "domain": "hr", key: True},
                },
            ),
            _caller(),
        )
        assert res.status == "error"
        assert res.error_code == "FORBIDDEN_AUTH_OVERRIDE"


def test_unauthenticated_restricted_dataset_remains_blocked():
    agent = KnowledgeDocumentAgent()
    res = agent.run(
        AgentRequest(
            task="scan payroll duplicates",
            params={
                "tool": "detect_duplicates",
                "tool_args": {"dataset_name": "payroll", "match_fields": ["employee_id"]},
            },
        ),
        _caller(role="manager", department_id="DPT-04"),
    )
    assert res.status == "error"
    assert res.error_code == "MISSING_AUTH_CONTEXT"


def test_unauthenticated_invoice_tolerance_override_remains_blocked():
    agent = KnowledgeDocumentAgent()
    res = agent.run(
        AgentRequest(
            task="reconcile INV-001",
            params={
                "tool": "reconcile_supplier_invoice",
                "tool_args": {"invoice_id": "INV-001", "amount_tolerance": 50.0},
            },
        ),
        _caller(role="manager", department_id="DPT-04"),
    )
    assert res.status == "error"
    assert res.error_code == "MISSING_AUTH_CONTEXT"


def test_unauthenticated_document_extraction_blocked_at_agent_boundary():
    agent = KnowledgeDocumentAgent()
    res = agent.run(
        AgentRequest(
            task="extract document",
            params={
                "tool": "extract_document_data",
                "tool_args": {
                    "file_name": "inv.txt",
                    "file_content_base64_or_text": "Total: 100 EGP",
                    "expected_doc_type": "invoice",
                },
            },
        ),
        _caller(role="manager", department_id="DPT-04"),
    )
    assert res.status == "error"
    assert res.error_code == "UNVERIFIED_CALLER"
    assert res.metadata["blocked_at"] == "agent_boundary"


def test_privileged_approval_cannot_use_caller_context_role_claims():
    agent = KnowledgeDocumentAgent()
    res = agent.run(
        AgentRequest(
            task="validate high value PO",
            params={
                "tool": "validate_policy_compliance",
                "tool_args": {
                    "action_payload": {
                        "action_type": "purchase_order",
                        "amount": 100000,
                        "department_id": "DPT-02",
                    }
                },
            },
        ),
        _caller(role="approver", department_id="DPT-02"),
    )
    # Must NOT become 'success' via CallerContext.role='approver'
    assert res.status != "success"
    assert res.metadata["auth_verified"] is False


def test_end_to_end_pending_approval_maps_to_approval_required():
    from abdelrahman.milestone_1.schemas.m1_schemas import ToolStandardResponse
    from abdelrahman.milestone_3 import knowledge_agent as ka_mod

    provider = _StaticAuthProvider(
        AuthContext(
            actor_id="EMP-002",
            roles=["Procurement Officer"],
            verified=True,
            auth_source="test_jwt",
        )
    )
    agent = KnowledgeDocumentAgent(auth_provider=provider)
    orig_entry = ka_mod.ALLOWED_TOOLS["validate_policy_compliance"]
    ka_mod.ALLOWED_TOOLS["validate_policy_compliance"] = (
        orig_entry[0],
        lambda _p: ToolStandardResponse(
            status="pending_approval",
            summary="Manager approval required.",
            approval_required=True,
            correlation_id=_p.correlation_id,
        ),
        orig_entry[2],
    )
    try:
        res = agent.run(
            AgentRequest(
                task="validate PO",
                params={
                    "tool": "validate_policy_compliance",
                    "tool_args": {"action_payload": {"action_type": "purchase_order", "amount": 100000}},
                },
            ),
            _caller(user_id="EMP-002", role="employee", department_id="DPT-02", correlation_id="corr-pa-1"),
        )
    finally:
        ka_mod.ALLOWED_TOOLS["validate_policy_compliance"] = orig_entry

    assert res.status == "approval_required"
    assert res.metadata["tool_status"] == "pending_approval"
    assert res.data["adapted_approval_required"] is True
    assert res.correlation_id == "corr-pa-1"


def test_end_to_end_correlation_id_mismatch_handled_safely():
    from abdelrahman.milestone_1.schemas.m1_schemas import ToolStandardResponse
    from abdelrahman.milestone_3 import knowledge_agent as ka_mod

    agent = KnowledgeDocumentAgent()
    orig_entry = ka_mod.ALLOWED_TOOLS["retrieve_policy"]
    ka_mod.ALLOWED_TOOLS["retrieve_policy"] = (
        orig_entry[0],
        lambda _p: ToolStandardResponse(
            status="success",
            summary="ok",
            correlation_id="corr-wrong-from-tool",
        ),
        orig_entry[2],
    )
    try:
        res = agent.run(
            AgentRequest(
                task="get policy",
                params={"tool": "retrieve_policy", "tool_args": {"query": "leave", "domain": "hr"}},
            ),
            _caller(correlation_id="corr-expected-1"),
        )
    finally:
        ka_mod.ALLOWED_TOOLS["retrieve_policy"] = orig_entry

    assert res.correlation_id == "corr-expected-1"
    assert res.metadata["tool_correlation_id"] == "corr-wrong-from-tool"
    assert res.metadata["correlation_id_mismatch"] is True
    assert any("corr-wrong-from-tool" in w for w in res.warnings)
