# SmartERP – HR tools + Employee Management Agent + Orchestrator (Mariam M.)

## Quick start (5 steps)
1. Install Python 3.11+ (Windows: tick "Add python.exe to PATH"). Open this folder in a terminal / VS Code.
2. `python -m venv .venv`  then activate it  (Windows: `.venv\Scripts\Activate.ps1`  | macOS/Linux: `source .venv/bin/activate`)
3. `pip install -r requirements.txt`
4. **Open the file `.env` and replace `paste_your_key_here` with your API key.** (Check `LLM_MODEL` too - it must be the exact model id your provider lists.)
5. `python -m smarterp_agents.check_llm`   -> must print "Everything works"
   `python -m smarterp_agents.chat`        -> talk to the assistant   (or just double-click `run.bat` on Windows / `./run.sh`)

No key yet? Everything still runs in limited rule-based mode (`python -m smarterp_agents.chat`). Tests never use your key: `python -m pytest -q`.

## How a request flows
```
you type a request (chat.py) -> Orchestrator (verify caller, input guard, route)
  -> Employee Management Agent: LLM chooses tools -> code validates the plan -> tools run (RBAC + validation)
  -> structured result (+ optional readable answer written by the LLM) -> you see: answer, tools used, warnings
  Writes (create/update/assign...) stop at "approval_required": type /yes to confirm or /no to cancel.
```

## .env settings (all in the `.env` file)
| Variable | Meaning |
|---|---|
| `LLM_API_KEY` | your secret key (the only value you must set) |
| `LLM_MODEL` | exact model id, default `qwen/qwen3-32b` (Groq). "HTTP 404/400" => fix this |
| `LLM_BASE_URL` | default Groq; change only for another OpenAI-compatible provider |
| `LLM_USER_SUFFIX` | `/no_think` (Qwen3 only: faster). Delete for other models |
| `LLM_SUMMARIZE` | `true` = LLM writes a readable answer (sends tool results to the provider). `false` for real HR data |
| `SMARTERP_TODAY` | pretend-today for the 2026 sample dataset. Delete to use the real date |
Real environment variables override `.env`. `.env` is git-ignored - never share or commit it.

---


14 tools, each with: Pydantic input validation, structured output envelope, RBAC, audit log,
transaction + try/except, error codes, tests.

```
pip install -r requirements.txt
python -m pytest -q                      # 289 tests, ~1 s, no other team member's code needed
```

## Calling a tool
```python
from smarterp_hr import Database, CallerContext, TOOLS
db  = Database.from_csv_dir("data")
ctx = CallerContext(user_id="EMP-005", role="manager", department_id="DPT-05")   # from auth, never from user text
result = TOOLS["get_employee"](db, ctx, employee_id="EMP-001")                    # or ... (db, ctx, {"employee_id": ...})
```
Every tool returns a plain dict:
`{tool, status, data, message, error_code, details, warnings, evidence, correlation_id, timestamp}`
`status` ∈ success | error | approval_required | insufficient_evidence.

`TOOLS` = name→function; `tool_catalog()` = name + allowed roles + JSON input schema (give it to the agent).
`TOOLS[name].input_schema / .output_schema` are available per tool.

## Tools & who may call them
| Tool | Roles | Row-level rule |
|---|---|---|
| get_employee | all | employee sees full record only for self, public view for others |
| create_employee / update_employee / assign_department | manager | cannot deactivate self; inactive can only be reactivated |
| get_supplier, get_purchase_order_status | all | – |
| update_order_status | all | PO approve/reject: manager/approver, no self-approval, PO > 50,000 needs manager (status `approval_required`) |
| get_payroll_summary | all | employee/approver: own payroll only; manager: anyone + aggregates |
| calculate_payroll | manager | dry-run by default (`persist=true` to save); paid rows are locked |
| calculate_attendance_summary | all | employee: own only |
| submit_leave_request | all | employee: own only; manager can file for others |
| calculate_performance_metrics | all | employee: own only |
| analyze_workforce_capacity | manager, approver | – |
| generate_hr_report | manager | – |

## Error codes
UNVERIFIED_CALLER, PERMISSION_DENIED, VALIDATION_ERROR (details = list of {field,message}), NOT_FOUND,
DUPLICATE_RECORD, EMPLOYEE_INACTIVE, ORDER_NOT_FOUND, INVALID_STATUS, INVALID_TRANSITION, STATE_CONFLICT,
APPROVAL_REQUIRED, SELF_APPROVAL_FORBIDDEN, RECEIPT_REQUIRED, INVALID_DATES, INVALID_PERIOD, LEAVE_OVERLAP,
INSUFFICIENT_BALANCE, NO_APPROVER, PAYROLL_NOT_FOUND, PAYROLL_ALREADY_PAID, BASE_SALARY_UNKNOWN, NO_DATA,
DB_ERROR, INTERNAL_ERROR.

## Assumptions to CONFIRM with the team (all in `config.py` / `suppliers_orders.py`)
1. `update_order_status` handles both `purchase` and `sales` (param `order_type`).
2. State machines: PO draft→pending_approval→approved|rejected, approved→received (needs a goods receipt);
   sales confirmed→processing→shipped→delivered.
3. POL-001: PO > 50,000 EGP must be approved by a **manager** (data: only managers ever approved POs).
4. Payroll = base + 10% allowances − 8% deductions (inferred from payroll.csv). Bonus is stored inside `allowances`.
5. Performance score = 0.4·quality + 30·on_time + 30·min(tasks/40,1); A≥85, B≥75, C≥65, else D.
   The CSV's stored ratings do NOT follow the metrics, so the tool returns both and warns on mismatch.
6. Overloaded ≥ 0.95 utilisation, underutilised < 0.70.
7. Leave days are calendar days (as in leave_requests.csv); balance is not deducted until approval (approval tool not in scope).
8. HR write tools are manager-only (the data has no separate "HR" role).

## Integration notes
- Replace `db.py` with the team's real DB layer (keep `query/one/execute/transaction`); SQL uses `?` placeholders (SQLite) – switch to `%s` for psycopg.
- `audit_events` gets one extra column `details` (JSON); drop it in `write_audit` if the shared schema must stay identical.
- `leave_available()` in `tools/attendance_leave.py` is a stand-in for Alaa's `check_leave_balance`.
- Wrap tools in FastAPI routes: build `CallerContext` from the verified JWT, then `return TOOLS[name](db, ctx, **body)`.
