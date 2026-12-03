# SmartERP — Integrated Department Prototype

SmartERP integrates the five department codebases behind one **Master Orchestrator**. The user can type a request in ordinary language; the orchestrator uses Groq tool calling to select registered department tools, execute one or more operations across departments, pass results between steps, and return a plain-language answer.

The project includes a Streamlit UI (`UI.py`) and Knowledge/Documentation RAG. n8n and the unfinished persisted invoice-review approval workflow are intentionally excluded. The terminal interface in `main.py` remains available.

## Departments
- `Procurement/` — supplier, product search, purchase request, supplier comparison, purchase planning, and draft purchase orders.
- `Inventory/` — stock availability, demand forecasting, stockout risk, replenishment planning, and goods-receipt tracking.
- `HR/` — employee, attendance, leave, payroll, department, and HR reporting tools.
- `Sales/` — quotations, sales orders, reservations, attendance/leave, and revenue analytics.
- `Knowledge_Document/` — policy retrieval/compliance, document extraction, invoice reconciliation, duplicate detection, record matching, and RAG retrieval (Milestones 1–3 plus the retained RAG/audit components).

## Setup (Windows PowerShell)
Run these commands from the folder containing `main.py`:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

Open the root `.env` file and add your Groq API key:

```env
GROQ_API_KEY=your_real_groq_api_key
GROQ_MODEL=openai/gpt-oss-120b
SMARTERP_DATA_DIR=./dataset
```

The API key is required for natural-language planning and tool selection. Do not share or commit `.env`. If you use another Groq model, make sure it supports function/tool calling.

## Run

```powershell
python main.py
```

Enter an employee ID, role, and optional department ID when prompted. Then type requests normally, for example:

- `Check whether we need to reorder any products.`
- `Find the available stock for SKU-001 and compare suppliers if stock is low.`
- `Check the status of purchase orders and identify any unmatched goods receipts.`
- `Find the policy for supplier invoice approval and explain the requirements.`
- `Check the leave balance for employee EMP-001.`

The model chooses from the tools registered by the department services. It can call multiple tools and departments during one request. If required information is missing, it should ask rather than invent values.

## Write-operation safety
Any operation classified as a write requires the user to type the exact word `YES` at the confirmation prompt. Any other response cancels that operation. Purchase-order creation is draft-only: it does not approve, submit, or send a purchase order.

## Programmatic use

```python
from shared.schemas import ToolRequest, UserContext
from orchestrator_workflow import run_workflow

user = UserContext(employee_id="EMP-001", role="admin")

# Natural-language request (requires GROQ_API_KEY)
answer = run_workflow("Check inventory and prepare a replenishment recommendation", user=user)
print(answer.message)

# Typed request (does not require an LLM call)
request = ToolRequest(
    department="inventory",
    tool="calculate_available_reserved",
    arguments={},
    user=user,
)
result = run_workflow(request)
print(result.model_dump())
```

## Shared data and integration notes
All department adapters use the shared CSV files in `dataset/`. The canonical dataset is based on the supplied Procurement copy so its additional supplier row and audit event are retained; Sales' `quotation_lines.csv` and `reservations.csv` are also included. The source archives were not identical: the Procurement copy had nine supplier rows while Sales and Knowledge/Documentation had eight, and Procurement had one additional audit event. The integrated dataset retains the Procurement version; confirm with the team that the additional supplier is intended business data.

`orchestrator.py` owns tool discovery, LLM planning, multi-tool execution, confirmation checks, and central logging. `orchestrator_workflow.py` accepts either natural-language text or a typed `ToolRequest`. Department business rules remain in their original tools/services.

## Tests
Run from the project root:

```powershell
python -m pytest tests Procurement/tests Inventory/tests HR/tests Sales/test_main.py Knowledge_Document/abdelrahman/milestone_1/tests Knowledge_Document/abdelrahman/milestone_2/tests -q
```

## Prototype limitations and security
- The terminal identity prompt is a development convenience, not authentication. Do not expose this application to a network or production users until a trusted login layer supplies verified identity and role information.
- CSV file locking is process-local and does not provide safe multi-process transactions. Use a transactional database before multi-user deployment.
- Department tools retain their own permission and validation behavior. Review roles and approval rules before production use.
- Natural-language planning depends on the configured Groq API and model availability. Tool execution remains deterministic and is validated by the department services.
- n8n workflows and the persisted invoice-review approval workflow are out of scope for this build.


## Milestone 3–4 support dependencies
The standalone top-level `smarterp_agents/` and `smarterp_hr/` directories have been removed. The modules still required by Abdelrahman’s Milestone 3/4 code are now organized under the project’s existing `shared/` package:

- `shared/agent_support/agents/` — agent contracts, guardrails, orchestrator support, and the compatibility app used by the milestone tests.
- `shared/hr_support/hr/` — `CallerContext`, audit helpers, and the HR tool/database support required by the milestone agent framework.
- Milestone 3/4 modules import these through `shared.agent_support.agents` and `shared.hr_support.hr`; there are no remaining Python imports from the removed top-level package names.

These are support modules, not a second Master Orchestrator: the project-level `orchestrator.py` remains the SmartERP Master Orchestrator used by the integrated application.

## Knowledge RAG (Milestones 3–4)
- Added Abdelrahman's Milestones 3 and 4 source modules under `Knowledge_Document/abdelrahman/`.
- Added the `rag_query` Master Orchestrator tool. It performs deterministic BM25 retrieval over the canonical `policies.csv` and `contracts.csv`, filters eligible chunks by the employee profile's role/domain before ranking, and returns citation metadata.
- Citation verification checks that returned chunk/document IDs exist in the authorized corpus; it is a structural check, not proof that generated prose is semantically entailed by a source.
- The unfinished M4 persisted document-review and invoice-review-gate modules and their dedicated tests have been removed from this delivery to avoid shipping an unintegrated workflow. The RAG citation module and SQLite audit sink are retained because the integrated agent application uses them.
- RAG prototype identity/roles are resolved from `dataset/employees.csv`. This is not production-grade login/JWT authentication.

## HR access control
- Employee-record viewing, employee updates, department assignment, payroll summaries, and HR reports are restricted at the HR service boundary to users with integration role `hr`, `admin`, or `system`.
- Other employees are denied these operations, including requests for another employee's record.
- Production deployment must bind `UserContext` to authenticated server-side identity rather than a user-editable UI role.


## Run the integrated prototype (Windows PowerShell)
```powershell
# From the SmartERP project root, after activating the virtual environment:
pip install -r requirements.txt
streamlit run UI.py
```
The terminal interface remains available with `python main.py`.

## Verification performed during this merge
- Python compilation completed.
- Integration + HR test suites: **52 passed**.
- Manual RAG smoke test returned an authorized citation.
- HR privacy smoke tests confirmed that a regular employee is denied access to another employee's record and an HR user can view it.
- The unfinished persisted invoice-review workflow and its tests were removed from this delivery. The RAG citation and SQLite audit tests remain.

## Integration verification note (2026-12-02)

The integrated HR service enforces employee-record privacy at the service boundary: only `hr` and `admin` roles can invoke employee-record, payroll-summary, department-assignment, update, and HR-report tools. Ordinary employees and managers are denied by this integration adapter. The standalone Milestone 3 HR agent is a separate component and has its own role model; do not expose it directly as an alternative route around `services/hr_service.py`.

The Knowledge & Documentation M1-M3 tools and RAG remain available through the integrated service. The unfinished Milestone 4 persisted invoice-review gate was removed, along with its dependent tests. Invoice reconciliation remains the existing M2 workflow; do not describe it as having persisted human-review approval.

Local verification performed after reorganizing the Milestone 3/4 dependencies into `shared/`:
- Python compilation: passed.
- Full pytest run after excluding the unfinished invoice-review workflow: **292 passed, 0 failed**. Python compilation: passed. Nine non-failing warnings remain (multiprocessing deprecation and pandas concatenation future warnings).
- Live Groq/API and browser-based Streamlit interaction were not tested; these require the team's API key and local runtime.
