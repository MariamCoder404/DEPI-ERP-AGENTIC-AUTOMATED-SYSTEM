# SmartERP — Integrated Department Prototype

SmartERP integrates the five department codebases behind one **Master Orchestrator**. The user can type a request in ordinary language; the orchestrator uses Groq tool calling to select registered department tools, execute one or more operations across departments, pass results between steps, and return a plain-language answer.

The project is delivered without a UI. Use the terminal entry point (`main.py`) or call the backend workflow programmatically. Knowledge/Documentation RAG is included. n8n and the unfinished persisted invoice-review approval workflow are intentionally excluded.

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

Enter your employee ID and the matching company email when prompted. SmartERP loads your role and department from `dataset/employees.csv`; you cannot assign yourself a role by typing it. Then type requests normally, for example:

- `Check whether we need to reorder any products.`
- `Find the available stock for SKU-001 and compare suppliers if stock is low.`
- `Check the status of purchase orders and identify any unmatched goods receipts.`
- `Find the policy for supplier invoice approval and explain the requirements.`
- `Show my payroll for 2026-10.`

The model chooses from the tools registered by the department services. It can call multiple tools and departments during one request. If required information is missing, it should ask rather than invent values.

## Write-operation safety
Authorized write operations execute immediately; there is no additional user confirmation prompt. Role-based access, input validation, business approval rules, segregation of duties, and purchase-order state transitions remain enforced. Purchase-order creation is draft-only: it does not approve, submit, or send a purchase order.

## Programmatic use

```python
from shared.schemas import ToolRequest, UserContext
from orchestrator_workflow import run_workflow

# In an application, construct this only after authenticating the employee.
# SmartERP reloads the role and department from employees.csv before execution.
user = UserContext(employee_id="EMP-020", role="manager", department_id="DPT-02")

# Natural-language request (requires GROQ_API_KEY)
answer = run_workflow("Compare suppliers for SKU-001", user=user)
print(answer.message)

# Typed request (does not require an LLM call)
request = ToolRequest(
    department="procurement",
    tool="compare_suppliers",
    arguments={"sku": "SKU-001", "quantity": 10},
    user=user,
)
result = run_workflow(request)
print(result.model_dump())
```

## Shared data and integration notes
All department adapters use the shared CSV files in `dataset/`. The canonical dataset is based on the supplied Procurement copy so its additional supplier row and audit event are retained; Sales' `quotation_lines.csv` and `reservations.csv` are also included. The source archives were not identical: the Procurement copy had nine supplier rows while Sales and Knowledge/Documentation had eight, and Procurement had one additional audit event. The integrated dataset retains the Procurement version; confirm with the team that the additional supplier is intended business data.

`orchestrator.py` owns tool discovery, LLM planning, multi-tool execution, guardrails, authorization checks, and central logging. `orchestrator_workflow.py` accepts either natural-language text or a typed `ToolRequest`. Department business rules remain in their original tools/services.

## Tests
Run from the project root:

```powershell
python -m pytest tests Procurement/tests Inventory/tests HR/tests Sales/test_main.py Knowledge_Document/abdelrahman/milestone_1/tests Knowledge_Document/abdelrahman/milestone_2/tests -q
```

## Prototype limitations and security
- The terminal demo login checks an employee ID and company email against the local CSV dataset. It is not production authentication. Do not expose this application to a network or production users until a trusted login layer supplies verified identity and role information.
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
- Employees can view their own profile and payslip, but cannot view another employee's individual payroll or list employee records.
- Managers can view employee records and department totals only within their own department. The HR department manager can access HR-wide employee and report operations.
- Employee updates and department assignments are restricted to the HR manager and the trusted internal system identity.
- Caller roles and departments are reloaded from `dataset/employees.csv`; a role typed into the terminal or included in a prompt is not authoritative.
- The terminal demo login checks the employee ID and matching company email. This is a prototype identity check, not production SSO/MFA.


## Run the backend (Windows PowerShell)
```powershell
# From the SmartERP project root, after activating the virtual environment:
pip install -r requirements.txt
python main.py
```

## Latest verification
- Full test suite: 303 passed, 0 failed (9 non-failing warnings).
- Python compilation passed.
- The top-level UI file and Streamlit dependencies have been removed from this backend-only package.
- Live Groq tool-calling and the Windows terminal login have not been tested in this environment; add your own `.env` API key and verify on your machine.


## Added deterministic query/report tools
The integrated backend also exposes shared, permission-checked operations for:
- Product catalog searches and product counts (Procurement/Inventory managers).
- Stock-filtered product lists (Inventory/Procurement managers).
- Supplier-product offer lists without requiring a supplier ID (Procurement/Inventory managers).
- Invoice lookup (Finance managers).
- The signed-in employee's leave balance; HR may retrieve another employee's balance.
- Purchase-request filtering (Procurement managers/HR).
- Attendance JSON reports for an employee (HR only) or an authorized department.
- Purchase-order and supplier/product counts within the caller's authorization scope.

Department names such as `Finance` and `Procurement` are resolved to canonical department IDs from `dataset/departments.csv`. The backend includes deterministic handling for common read/report requests so users do not need to supply internal IDs when a department name is sufficient.

Reports are written to `output/reports/` and their JSON data is also returned to the terminal. The LLM tool list is filtered by the signed-in user's role and department to reduce request size and Groq TPM pressure. This reduces token usage but does not guarantee a provider request can never exceed a model's current TPM limit.
