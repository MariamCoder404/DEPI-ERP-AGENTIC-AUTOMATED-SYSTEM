# Milestone 3 — Knowledge & Document Agent (`knowledge_document`)

Integrates Abdelrahman's six deterministic M1/M2 tools into the current `shared.agent_support.agents` Orchestrator without modifying M1/M2 authorization rules or mutating CSV datasets. Caller context uses `shared.hr_support.hr.core.CallerContext`.

## Components
- `context_bridge.py`: Fail-closed `ContextBridge` and `TrustedAuthProvider` interface. Never fabricates `AuthContext(verified=True)` from `CallerContext`, never copies `CallerContext.role` or `department_id` into trusted roles, and rejects caller-supplied auth overrides.
- `response_adapter.py`: Lossless `ToolStandardResponse` → `StructuredResult` adapter preserving `tool_status`, `approval_required`, `evidence`, `constraints`, `validation_messages`, and correlation ID mismatch diagnostics.
- `knowledge_agent.py`: Deterministic `KnowledgeDocumentAgent(BaseAgent)` exposing an explicit 6-tool allowlist, Pydantic input validation, agent-boundary auth gating for `extract_document_data`, and output guardrails.

## Running Tests
```bash
PYTHONPATH="$PWD" python3 -m pytest abdelrahman/milestone_3 -q
```
