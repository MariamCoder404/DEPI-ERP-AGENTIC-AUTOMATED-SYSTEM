# SmartERP — Procurement Agent

A terminal-based AI procurement assistant backed by the supplied SmartERP CSV dataset.

## What it can do

The agent uses Groq tool calling to select deterministic Python functions. Python reads and updates the CSV files; the LLM does not invent records or perform database calculations itself.

### Core procurement tools

1. `create_supplier` — add a supplier.
2. `get_supplier_products` — retrieve a supplier's catalog.
3. `create_purchase_request` — create an OPEN purchase request.
4. `compare_suppliers` — compare available supplier offers for a SKU and quantity.
5. `generate_purchase_plan` — calculate suggested purchases using requests, inventory, reorder points, purchase orders, and goods receipts.
6. `create_purchase_order_draft` — create a DRAFT purchase order only.

### Read-only discovery helper

- `search_products` — find active products by SKU, name, or category and show supplier offers. This lets the agent discover real SKUs from the dataset when the user describes a product by name.

## Project structure

```text
Procurement/
├── .env.example
├── .gitignore
├── README.md
├── requirements.txt
├── main.py
├── agent.py
├── dataset/
│   ├── suppliers.csv
│   ├── supplier_products.csv
│   ├── products.csv
│   ├── employees.csv
│   ├── purchase_requests.csv
│   ├── purchase_orders.csv
│   ├── purchase_order_lines.csv
│   ├── inventory_balance.csv
│   ├── goods_receipts.csv
│   ├── audit_events.csv
│   └── other SmartERP CSV files
├── tools/
│   ├── __init__.py
│   ├── milestone_1_tools.py
│   └── milestone_2_tools.py
└── tests/
    └── test_procurement_tools.py
```

The complete supplied dataset is installed in the project-level `dataset/` folder. The tools use this folder directly; there is no nested dataset path to configure.

## Setup (Windows PowerShell)

Open PowerShell in the folder containing `main.py`.

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Create your local `.env` file from the example:

```powershell
Copy-Item .env.example .env
notepad .env
```

Add your own Groq API key:

```env
GROQ_API_KEY=your_actual_groq_api_key
GROQ_MODEL=openai/gpt-oss-120b
```

Do not share your `.env` file or commit it to Git. The `.env` file is ignored by `.gitignore`.

## Run

```powershell
python main.py
```

Write a request across multiple lines, then type `SEND` on a separate line. Type `exit` or `quit` at the beginning of a new request to close the program.

Example:

```text
Find the product named Product 001.
Compare suppliers that can provide 100 units.
Recommend the best option based on price and delivery time.
Do not create a purchase order.
SEND
```

## Run the local tests

Install pytest if you want to run the test suite:

```powershell
pip install pytest
python -m pytest -q
```

The tests use a temporary copy of the dataset. They do not modify your working CSV records.

## Dataset behavior and safeguards

- Read operations use the CSV files in `dataset/`.
- Supplier creation, purchase request creation, PO draft creation, and audit logging update the corresponding CSV files.
- `create_purchase_request` creates an `open` request only; it does not approve it.
- `create_purchase_order_draft` creates a `draft` PO only; it does not approve, submit, or email the order.
- PO drafting validates that the supplier is active, each product is active and available from that supplier, quantities are positive, and each line meets the supplier MOQ.
- Supplier comparison uses available active supplier offers and ranks MOQ-eligible suppliers by total price, lead time, quality, and reliability.
- Purchase planning includes open/approved requests, aggregates warehouse inventory and reorder points, and subtracts quantities already received from active purchase-order lines.
- Budget validation, PO approval, supplier email/API integration, authentication, and multi-user database transactions are not implemented in this local prototype.
- CSV files are suitable for a local prototype, not concurrent production use. For the integrated SmartERP system, move these operations to the team's shared database and enforce RBAC and approval workflows there.

## Notes

- Reliability and quality scores use a 0-to-1 scale (for example, `0.90`), while supplier rating uses a 0-to-5 scale.
- Use actual product SKUs, supplier IDs, and employee IDs from the CSV dataset. The agent can search product names and SKUs using `search_products`.

## Milestone 4 — Procurement Dashboard

A read-only Streamlit dashboard is included at `frontend/procurement_dashboard/app.py`.
It provides:

- Purchase-order status overview and searchable-by-status table, including calculated PO line totals.
- Purchase-request status overview.
- Procurement recommendations using the existing deterministic `generate_purchase_plan()` function from Milestone 2.
- Budget overview filtered to the Procurement department (`DPT-02`) and selectable by period.

### Run the dashboard (Windows PowerShell)

Install the dependencies from the project root (the folder containing `main.py`):

```powershell
python -m pip install -r requirements.txt
streamlit run frontend/procurement_dashboard/app.py
```

The dashboard opens in your browser, normally at `http://localhost:8501`.

### Important design/safety notes

- The dashboard is separate from `main.py`; your existing terminal-based Procurement Agent remains unchanged and can still be started with `python main.py`.
- The dashboard reads the existing CSV dataset and does not write, approve, submit, or email purchase orders.
- Recommendations reuse the existing Milestone 2 planning logic rather than duplicating its calculations.
- Budget figures are displayed from `budgets.csv`; this dashboard does not implement budget validation or reserve funds for a PO.
- This latest Procurement package has no FastAPI service or Master Orchestrator interface. To avoid destabilizing the working standalone agent, this milestone dashboard reads the local dataset directly. Shared-database/API and Master Orchestrator integration remain part of the team's later system-integration work.
