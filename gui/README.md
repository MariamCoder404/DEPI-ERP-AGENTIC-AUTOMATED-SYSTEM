# SmartERP GUI

A single-page web workspace for the SmartERP multi-agent backend:
**sign-in → chat workspace → analytics**, with logout, session reset, role-based
sidebar hints, quick-prompt chips, and explicit access-denied feedback.

The backend is unchanged — this package only *presents* it.

---

## Run

```bash
# from the SmartERP project root
python -m gui.server
# → http://127.0.0.1:8000
```

| Env var | Default | Purpose |
|---|---|---|
| `SMARTERP_GUI_HOST` | `127.0.0.1` | bind address |
| `SMARTERP_GUI_PORT` | `8000` | port |
| `SMARTERP_DEMO_ACCOUNTS` | `1` | publish demo sign-in chips (set `0` to hide) |
| `GROQ_API_KEY` | — | enables the LLM planner; without it the workspace still works |

No new dependencies — `fastapi`, `uvicorn` and `pandas` are already required by the project.

---

## Files

| File | Role |
|---|---|
| `server.py` | FastAPI app: sessions, chat, analytics, static hosting |
| `capabilities.py` | role → permitted actions, restricted actions, quick prompts, agents |
| `analytics.py` | role-scoped KPI / chart / status computation |
| `validate_chips.py` | proves every quick-prompt chip succeeds against the real backend |
| `static/index.html` | SPA markup (sign-in + workspace) |
| `static/app.css` | design system (dark theme, badges, cards, charts, responsive) |
| `static/app.js` | client logic + hand-rolled SVG charts (no CDN, works offline) |

---

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/` | SPA |
| `GET` | `/api/meta` | departments, demo accounts, tool count, LLM status |
| `POST` | `/api/login` | `{employee_id, email}` → `{token, profile, capabilities}` |
| `POST` | `/api/logout` | destroy session |
| `GET` | `/api/session?token=` | restore profile + conversation after reload |
| `POST` | `/api/session/reset` | clear the conversation (permissions unchanged) |
| `POST` | `/api/chat` | `{token, message}` → `{status, message, tools, llm, hint}` |
| `GET` | `/api/analytics?token=` | role-scoped KPIs, charts, status rows |

---

## Security model

1. **Identity is established once** at `/api/login` by checking `dataset/employees.csv`
   (`active=True` + email match via `hr_service.authenticate_user`). The browser only
   ever holds an opaque 32-byte token; sessions live in server memory.
2. **Role and department are never read from the client.** Every request rebuilds the
   `UserContext` from the server-side session and re-resolves it through
   `shared.identity.resolve_user_context`, so a role changed in the CSV takes effect
   on the very next request.
3. **The privileged `SYSTEM` identity is unreachable** through this API — no code path
   lets a client supply it.
4. **Chat serialises writes** behind one lock, because the dataset is CSV (no
   transactions, no cross-process locking).
5. **Login is throttled** (8 attempts / 5 min per client+employee id).
6. **Guardrails run before anything else** — `handle()` applies `check_input` first,
   so injection attempts are blocked even when the fast-route would have matched.

### LLM + deterministic fallback

```
handle()
  ├─ check_input()            guardrails
  ├─ _fast_route()            regex → direct tool call (no LLM cost)
  └─ Groq tool-calling loop   free-form NLP
```

`_fast_route` runs **before** the Groq client is ever touched, so the GUI observes
which layer answered (via a spy on `_fast_route`) and labels the reply honestly as
`LLM planner` or `deterministic`. If the key is missing, invalid, or the network is
down, the request degrades to the fast-route and finally to a friendly message that
lists the chips that *do* work — **the workspace never hard-fails**.

### Response classification

| `status` | Meaning | UI treatment |
|---|---|---|
| `success` | tool/LLM answered | normal bubble |
| `denied` | RBAC / scope refusal | 🔒 **Access denied** banner + role hint |
| `blocked` | input guardrail fired | ⚠ **Request blocked** banner |
| `unavailable` | LLM infra failure | amber banner + deterministic notice |
| `error` | unexpected | red banner |

When the backend returns only `Operation completed successfully.` with the real
payload in `data`, the server renders the payload (Markdown table / key-value) so the
user actually sees the answer instead of a placeholder.

---

## Visibility scopes

`capabilities.scope_of()` drives both the sidebar and the dashboard:

| Scope | Who | Sees |
|---|---|---|
| `self` | employee | own profile, payslip, leave, attendance + **locked** cards explaining what is hidden |
| `department` | manager (non-HR) | own-department headcount / payroll / attendance / budget |
| `approver` | approver | purchase-order pipeline only |
| `company` | HR manager (`DPT-05`) | everything |

Analytics never grants access — it is presentation only. Metrics outside the scope
are returned as `locked: true` with a `lock_reason`, rendered as hatched
**Restricted** cards rather than silently omitted, so the user learns *why* a figure
is missing.

---

## Validation

```bash
python gui/validate_chips.py
```

Runs every quick-prompt chip for every role/department against the real backend and
prints any that do not return `success`. The shipped chips are all clean; this script
exists because the UI must never promise a prompt the backend will deny.

> Note: a few chips mutate data (e.g. *Change email of EMP-002 to …*, *Approve
> PO-006*). Re-running the script twice makes those report a state conflict rather
> than a permission failure — restore `dataset/` from the archive if you need a
> pristine run.

---

## Verified behaviour

| Requirement | Where |
|---|---|
| Sign-in checks the worker is in the project data | `POST /api/login` → `authenticate_user` |
| Routes to the chat workspace | sign-in screen hides, workspace mounts |
| Log out / switch accounts | `POST /api/logout` → returns to sign-in |
| ERP analytics visuals | 15 KPIs, 14 SVG charts (bars / donut / line / area / dotted), status rows |
| Role-based sidebar hints | `capabilities_for()` → *You can ask for* / *Restricted for you* / *Agents in reach* |
| Active role & agent badges | top bar: `Manager · Human Resources`, `DPT-05`, pulsing agent badge |
| Quick-prompt chips | role + department specific, all validated |
| Session reset | `POST /api/session/reset` clears history, keeps permissions |
| Access-denied feedback | 🔒 banner, backend reason, and a *you can ask for…* hint line |
