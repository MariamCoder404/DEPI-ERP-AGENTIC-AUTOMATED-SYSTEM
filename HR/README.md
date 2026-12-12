# Smart ERP - Employee Management Agent (Mariam M.)

Milestone 1 tools: `get_employee`, `get_supplier`, `get_purchase_order_status`, `get_payroll_summary`
Milestone 2 tools: `update_employee`, `assign_department`, `update_order_status`, `generate_hr_report`
Milestone 3: `Employee Management Agent` (Groq LLM picks the tool, system executes it, work is verified).

## Run
```bash
pip install -r requirements.txt
cp .env.example .env            # put your Groq key in .env
# .env.example defaults to openai/gpt-oss-120b (supports Groq tool calling).
python main.py                  # add --reset to restore the CSVs, --json to see structured output
python -m pytest -q             # 40 tests, no API key/network needed
```
Demo logins (id + email): `EMP-001 / employee001@company.com` (employee), `EMP-005` (HR manager),
`EMP-007` (approver), `EMP-020` (Procurement manager), `EMP-010` (Finance manager). Email = `employeeNNN@company.com`.

## Model configuration
The default model is `openai/gpt-oss-120b`. The previous default, `llama-3.3-70b-versatile`,
was deprecated by Groq for developer/free usage in August 2026. If you already have a `.env`
file, update its `GROQ_MODEL` value as well; changing `.env.example` does not overwrite an
existing `.env`.

## Who can do what (enforced in code, not by the LLM)
| Tool | employee | manager | approver |
|---|---|---|---|
| get_employee | own only | own dept (HR: all) | own only |
| get_payroll_summary | own only | own + dept totals (HR: anyone) | own only |
| get_supplier / get_purchase_order_status | no | yes | yes |
| update_employee / assign_department | no | HR manager only | no |
| update_order_status | no | approve/reject; Procurement mgr also draft->pending, approved->received | all transitions |
| generate_hr_report | no | own dept (HR: all, incl. payroll) | no |

## Guardrails
- Input: length/empty check, control-char strip, prompt-injection patterns (EN + AR), strict pydantic validation (`extra=forbid`, id regexes).
- Identity comes from the login (`CallerContext`), never from the prompt. The LLM only sees tools the role may use, and the registry re-checks RBAC.
- Writes: dry-run preview -> user types `yes` -> real write -> value re-read from the CSV (`verified`).
- Output: blocks system-prompt/API-key leaks, redacts employee ids that never appeared in tool results, blocks fake "I updated..." claims.
- Every tool call (success/denied/error) is appended to `data/audit_events.csv` with a correlation id.

Data lives in `data/` (working copy, modified by write tools) and `data_seed/` (original). Reports go to `output/reports/`.
