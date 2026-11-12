# SmartERP — Procurement Component

This folder contains the Procurement component for the first three project milestones.

## Project structure

- `tools/milestone_1_tools.py`: supplier creation, supplier catalog lookup, purchase-request creation.
- `tools/milestone_2_tools.py`: supplier comparison, purchase planning, purchase-order draft creation.
- `agent.py`: LLM agent that can call the six deterministic tools.
- `main.py`: FastAPI application exposing the tools and agent.
- `dataset/`: add the CSV files from `SmartERP_Synthetic_Dataset.zip` here.
- `tests/`: add your milestone tests here.

## Setup

Use Python 3.10 or newer.

```bash
python -m venv .venv
```

Activate the virtual environment, then install dependencies:

```bash
pip install -r requirements.txt
```

Place the extracted CSV files directly inside `dataset/` (for example, `dataset/suppliers.csv`). Create a `.env` file containing:

```env
OPENAI_API_KEY=your_key_here
OPENAI_MODEL=gpt-4o-mini
```

Never commit `.env` to source control. The included `.gitignore` excludes it.

## Run the API

From this folder, run:

```bash
uvicorn main:app --reload
```

Open `/docs` in your browser to try the endpoints.

## Important behavior and current limitations

- The tools read and update CSV files in `dataset/`. They are suitable for an initial prototype, not concurrent multi-user production use. CSV updates can overwrite each other if two requests write at the same time.
- `create_purchase_request` creates a request with `open` status; it does not approve it.
- `create_purchase_order_draft` creates a `draft` PO only. It does not approve, submit or email the order.
- Supplier comparison is deterministic (MOQ eligibility, estimated total price, lead time, quality); it is not an AI score.
- Purchase planning uses open/approved requests, on-hand minus reserved stock, and quantities on selected active PO statuses. Review these business rules with the team before integration.
- Budget validation is not included because ownership and approval rules need to be agreed with the Finance/ERP team.
- Authentication and RBAC are not implemented here. Integrate the team's shared authentication and permission checks before exposing write endpoints beyond local development.
- For the integrated team application, migrate CSV-backed operations to the shared database/API rather than having each component independently modify CSV files.
