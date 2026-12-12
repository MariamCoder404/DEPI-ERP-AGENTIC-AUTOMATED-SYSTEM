# 🧠 SmartERP

**Talk to your ERP like you'd talk to a colleague.**

SmartERP is an AI-powered assistant that connects five business departments behind one smart orchestrator. Type a request in plain English (or Arabic), and SmartERP picks the right tools, runs them across departments, and answers in plain language, while enforcing who is allowed to see and do what.

> *"Find the available stock for SKU-001 and compare suppliers if stock is low."*
> One sentence. Inventory check → supplier comparison → a clear answer.

---

## ✨ Highlights

- **One assistant, five departments**: Procurement, Inventory, HR, Sales, and Knowledge & Documents.
- **Natural language in, real actions out**: an LLM (Groq) chooses tools; deterministic Python executes them.
- **Security by design**: roles and permissions are enforced in code, never by the prompt. Identity always comes from the employee dataset.
- **Safe purchasing**: purchase orders are created as **drafts only**. Nothing is approved or sent automatically.
- **Cited answers**: policy and contract questions return traceable citations (BM25 retrieval).
- **Works without the LLM too**: common requests are handled by a fast, deterministic router.
- **Three ways to use it**: terminal, web GUI, or Python API.

---

## 🏗️ How it works

```
You ──► Guardrails ──► Identity check ──► Fast-route (regex) ──┐
                                                               ├──► Department tools ──► CSV dataset
                          Groq LLM tool-calling loop ──────────┘
```

1. Your message is screened for prompt-injection.
2. Your role and department are loaded from `dataset/employees.csv`. You can't claim a role by typing it.
3. Common requests are answered instantly by the fast-route. Everything else goes to the LLM, which picks tools.
4. Every tool call is re-authorized, validated, and logged.

---

## 🏢 Departments

| Department | What it does |
|---|---|
| **Procurement** | Search products, compare suppliers, plan purchases, create purchase requests and draft POs |
| **Inventory** | Stock levels, demand forecasting, stockout risk, replenishment plans, goods receipts |
| **HR** | Employee profiles, payroll, reports, PO status and approvals |
| **Sales** | Quotations, sales orders, inventory reservations, revenue analytics |
| **Knowledge & Docs** | Policy retrieval and compliance, invoice reconciliation, duplicate detection, RAG search |

---

## 🚀 Quick start

**1. Install**

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**2. Configure**: create a `.env` file in the project root:

```env
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-120b
SMARTERP_DATA_DIR=./dataset
```

> The model must support tool calling. Never commit `.env`.

**3. Run**

```bash
python main.py
```

Sign in with an employee ID and matching company email (for example `EMP-020` / `employee020@company.com`), then start asking.

**Prefer a web UI?**

```bash
pip install fastapi uvicorn
python -m gui.server               # → http://127.0.0.1:8000
```

---

## 💬 Try asking

- `Check whether we need to reorder any products.`
- `Compare suppliers for SKU-001, quantity 100.`
- `Show my payroll for 2026-10.`
- `What is the policy for supplier invoice approval?`
- `What is the status of PO-006?`

---

## 🔐 Who can do what

| Role | Typical access |
|---|---|
| **Employee** | Own profile, payslip, leave balance, policy search |
| **Manager** | Own department's data and tools; HR manager sees company-wide HR |
| **Approver** | Purchase-order pipeline: approve, reject, mark received |

Blocked requests get a clear **Access denied** message rather than a silent failure.

---

## 🧑‍💻 Use it from code

```python
from shared.schemas import ToolRequest, UserContext
from orchestrator_workflow import run_workflow

user = UserContext(employee_id="EMP-020", role="manager", department_id="DPT-02")

# Natural language
print(run_workflow("Compare suppliers for SKU-001", user=user).message)

# Typed request (no LLM call)
result = run_workflow(ToolRequest(
    department="procurement", tool="compare_suppliers",
    arguments={"sku": "SKU-001", "quantity": 10}, user=user))
print(result.data)
```

---

## 📁 Project structure

```
SmartERP/
├── main.py                  # Terminal app
├── orchestrator.py          # The brain: tools, routing, LLM loop
├── orchestrator_workflow.py # run_workflow() entry point
├── services/                # Department adapters
├── Procurement/  Inventory/  HR/  Sales/  Knowledge_Document/
├── shared/                  # Permissions, identity, schemas, CSV database
├── gui/                     # FastAPI server + web app
├── dataset/                 # Shared CSV data
└── tests/                   # Integration and scenario tests
```

---

## 🧪 Tests

```bash
python -m pytest tests Procurement/tests Inventory/tests HR/tests Sales/test_main.py \
  Knowledge_Document/abdelrahman/milestone_1/tests \
  Knowledge_Document/abdelrahman/milestone_2/tests -q
```

No API key or network needed for the test suite.

---

## ⚠️ Prototype notes

- **Demo login only**: employee ID plus email is not production authentication. Don't expose this to a network or real users without a proper identity layer.
- **CSV storage**: great for a prototype, not safe for multiple concurrent users. Use a real database before scaling.
- **Writes run immediately** when the user is authorized; business rules and approvals still apply.
- **Forecasts** are an explainable baseline, not a validated ML model.

---

## 🛠️ Built with

Python · Pydantic · pandas · Groq (LLM tool calling) · FastAPI · pytest

---

*Built as a DEPI graduation project.*
