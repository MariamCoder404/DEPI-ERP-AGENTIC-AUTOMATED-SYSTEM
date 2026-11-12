# Milestone 3 – Employee Management Agent + Orchestrator skeleton

```
python -m pytest -q                 # 482 tests, ~2 s, no network, never uses your key
python -m smarterp_agents.chat      # interactive console (uses .env)
python -m smarterp_agents.check_llm # verify key/model
python -m smarterp_agents.demo      # scripted walkthrough
```

## Request flow
```
user text ──► Orchestrator ──► (verify caller · input guard · route · audit) ──► Agent.run(request, ctx)
                                                                   │
        Employee Management Agent:  role-filtered tool catalog ─► LLM proposes JSON plan ─► code validates plan
        ─► tools run (RBAC + validation again) ─► ONE StructuredResult   (writes wait for a signed confirmation)
```
The LLM only *proposes*; it never runs tools, never sees tool results, never sees tools the caller's role can't use.

## The contract (`contracts.py`) – share this file with the team
```python
class BaseAgent:   name, description, keywords, id_prefixes;   run(request: AgentRequest, ctx: CallerContext) -> StructuredResult
StructuredResult:  agent, status, message, data, error_code, warnings, evidence, correlation_id, metadata
status ∈ success | partial | error | needs_clarification | approval_required | insufficient_evidence
```
`run()` must never raise. Teammates verify themselves with
`verify_agent_contract(MyAgent(...), ctx)` (returns `[]` when OK) and replace their stub with
`orchestrator.register(MyAgent(...))` (same `name`).

## Configure the LLM
Edit the `.env` file (see README.md). `python -m smarterp_agents.check_llm` tests the key, the model id and a real
agent request, and explains failures (401 = bad key, 404/400 = wrong `LLM_MODEL`/URL, 429 = free-tier rate limit).
Max 3 LLM calls per request (plan + one repair + optional written answer). Rate-limit/5xx -> retry with backoff -> fallback to a
limited read-only rule-based planner (also used when no key is set). Qwen `<think>` blocks and ```json fences are stripped.

## Guardrails
| Layer | What it does |
|---|---|
| Input | length/empty/control chars; blocks obvious prompt-injection phrases (EN + AR); weak signals only warn |
| Role-filtered catalog | LLM is shown only tools the caller's role may call |
| Plan validation | unknown/forbidden tool, >4 steps → `PLAN_REJECTED`, nothing runs; bad JSON → 1 repair then fallback |
| Tools | re-check RBAC; validate every arg; unknown args rejected (`ctx`, `role`, `user_id` smuggling fails) |
| Writes | `approval_required` + HMAC-signed plan (bound to user, exact steps, 10-min TTL); re-validated on execution; stops at first failure |
| Output | secrets redacted, message truncated, warnings/evidence de-duplicated |
| Written answer | 2nd LLM call has NO tools and plain-text output only; structured `data.steps` stays the source of truth |
| Audit | every tool call + `agent.run` + orchestrator `route` share one `correlation_id` |

Confirmation round-trip: first call returns `status="approval_required"` and `data["plan"]`; the UI shows
`data["pending_actions"]`; on "Confirm" call again with `params={"approved_plan": plan, "agent": "employee_management"}`.

## Decisions to confirm with the team
1. ONE "Employee Management Agent" owns all 11 HR tools (milestone plan) – the project plan splits HR into 4 agents.
2. `get_supplier`, `get_purchase_order_status`, `update_order_status` are NOT in this agent (Procurement/Sales agents should use them from `smarterp_hr.TOOLS`).
3. Stub names/owners in `stubs.py` (Finance has no owner in the milestone plan).
4. Alaa's `record_attendance` / `check_leave_balance`: `agent.register_tool(fn, "description")` once delivered (must use the same `@tool` decorator).

## Known limits (by design for Milestone 3)
* A step cannot use another step's output, and there is no search-by-name tool, so "move Ahmed to Sales" → the agent asks for an employee ID.
* The Orchestrator routes a prompt to ONE agent (highest keyword score; ties ask the user). Splitting one prompt into sub-tasks and merging results = Milestone 4 (plug a router in via `Router.route`).
* The live LLM call is untested here (no internet in the build sandbox): the HTTP client is tested against a mocked server only.
