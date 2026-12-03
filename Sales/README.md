# SmartERP Sales Department

Sales tools and agents for the SmartERP project. The FastAPI interface has been removed; the integration layer will provide the unified UI/API.

## Structure

- `main.py`: simple terminal runner for local testing.
- `agent.py`: Sales Agent and Analytics Agent planning/routing.
- `tools/sales_tools.py`: validated department tools, permissions, CSV operations, and audit logging.
- `SmartERP_Synthetic_Dataset/`: supplied synthetic CSV data.
- `test_main.py`: automated tests.

## Setup (Windows PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item env.example .env
```

Set `LLM_API_KEY` in `.env` to enable LLM-based tool selection. If it is empty, the built-in rule-based planner is used. The default LLM endpoint/model remain the values supplied by the original project (xAI / `grok-4`).

## Run

```powershell
python main.py
```

Use an employee token such as `token-EMP-001`, choose an agent, enter a request, and type `SEND` on a new line. Type `EXIT` to quit.

## Tests

```powershell
python -m pytest -q
```

The application creates empty `quotation_lines.csv` and `reservations.csv` files on first run if they are absent, because the submitted dataset did not include these tables although the corresponding tools require them.
