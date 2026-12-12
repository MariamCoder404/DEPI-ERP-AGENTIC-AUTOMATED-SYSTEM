"""SmartERP web GUI - FastAPI backend.

Design rules (these mirror the backend's own security model):

  1. Identity is established ONCE at /api/login against ``dataset/employees.csv``
     and stored server-side. The browser only ever holds an opaque session token.
  2. Role and department are NEVER read from the client. Every request rebuilds
     the ``UserContext`` from the server-side session and re-resolves it through
     ``shared.identity.resolve_user_context`` (canonical dataset lookup).
  3. The privileged ``SYSTEM`` identity is not reachable through this API.
  4. Chat falls back to the deterministic fast-route when the Groq LLM is
     unavailable, so the workspace never hard-fails.

Run:  python -m gui.server   (from the SmartERP project root)
"""
from __future__ import annotations

import os
import re
import secrets
import sys
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

# --- make the project root importable no matter how the server is launched ---
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from config.settings import DATASET_DIR, ROOT_DIR
from gui.analytics import build_analytics
from gui.capabilities import capabilities_for, denied_hint, department_name, role_label
from shared.identity import IdentityError, resolve_user_context
from shared.schemas import OrchestratorResponse, UserContext
from services.hr_service import authenticate_user

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="SmartERP GUI", version="1.0.0", docs_url=None, redoc_url=None)


# --------------------------------------------------------------------------- #
# Session store (server-side; the client only holds the token)
# --------------------------------------------------------------------------- #
class Session:
    __slots__ = ("token", "user", "created", "last_seen", "history", "llm_used")

    def __init__(self, token: str, user: UserContext):
        self.token = token
        self.user = user
        self.created = time.time()
        self.last_seen = time.time()
        self.history: list[dict] = []
        self.llm_used = True


SESSIONS: dict[str, Session] = {}
SESSIONS_LOCK = threading.Lock()
SESSION_TTL = 8 * 3600

# Serialises writes into the shared CSV dataset (no multi-process transactions).
DATA_LOCK = threading.RLock()

# Naive per-identifier login throttling (prototype-grade).
_LOGIN_FAILURES: dict[str, deque] = defaultdict(deque)
LOGIN_WINDOW = 300.0
LOGIN_MAX_ATTEMPTS = 8


def _throttled(key: str) -> bool:
    now = time.time()
    hits = _LOGIN_FAILURES[key]
    while hits and now - hits[0] > LOGIN_WINDOW:
        hits.popleft()
    return len(hits) >= LOGIN_MAX_ATTEMPTS


def _record_failure(key: str) -> None:
    _LOGIN_FAILURES[key].append(time.time())


def _session(token: str | None) -> Session | None:
    if not token:
        return None
    with SESSIONS_LOCK:
        s = SESSIONS.get(token)
        if s is None:
            return None
        if time.time() - s.last_seen > SESSION_TTL:
            SESSIONS.pop(token, None)
            return None
        s.last_seen = time.time()
        return s


def _trusted_user(s: Session) -> UserContext:
    """Re-resolve identity from the canonical dataset on every single request."""
    return resolve_user_context(s.user)


# --------------------------------------------------------------------------- #
# Response helpers
# --------------------------------------------------------------------------- #
_HARD_DENY = (
    "access denied", "permission denied", "permission_denied", "not authorized",
    "you are not allowed", "you're not allowed", "you can only", "you may only",
    "segregation of duties", "is not allowed to", "forbidden", "requires a valid active",
    "no access", "unverified caller", "sign in before", "unsupported role for rag",
    "restricted to ", "lack invoice reconciliation permission",
    "cannot approve", "cannot change your own role",
)

_BLOCK_DENY = (
    "i can't process that request", "i can't share internal", "too long",
    "please type a request", "attempts to override",
)

_INFRA_DENY = (
    # missing / rejected credentials
    "groq_api_key", "the groq package is not installed", "invalid api key",
    "invalid_api_key", "authenticationerror",
    # Groq / OpenAI-style SDK error envelopes
    "error code: 4", "error code: 5", "error code: 429",
    "apiconnectionerror", "badrequesterror", "ratelimiterror",
    "internalservererror", "apierror",
    # transport failures
    "connection", "timed out", "timeout", "max retries", "unreachable",
    "name resolution", "ssl", "winerror", "temporary failure",
    "failed to establish", "newconnectionerror", "connecttimeout",
    "no connection could be made", "getaddrinfo",
)

# Set by the _fast_route spy: did the deterministic layer answer this request?
_FAST_HIT: dict = {"hit": False, "result": None}
_FAST_SPY_INSTALLED = False


def _install_fast_spy() -> None:
    """Observe when ``MasterOrchestrator._fast_route`` short-circuits the LLM.

    ``handle()`` runs the fast-route *before* it ever touches the Groq client, so
    a matching request never costs an LLM round-trip. We only need to know that it
    happened so the UI can honestly label the answer "deterministic" instead of
    "LLM planner". Behaviour is unchanged.
    """
    global _FAST_SPY_INSTALLED
    if _FAST_SPY_INSTALLED:
        return
    from orchestrator import orchestrator

    original = orchestrator._fast_route

    def _spy(text: str, user: UserContext):
        result = original(text, user)
        if result is not None:
            _FAST_HIT["hit"] = True
            _FAST_HIT["result"] = result
        return result

    orchestrator._fast_route = _spy
    _FAST_SPY_INSTALLED = True


def _contains(msg: str, needles) -> bool:
    low = (msg or "").lower()
    return any(n in low for n in needles)


def _classify(resp: OrchestratorResponse, llm_used: bool) -> str:
    msg = resp.message or ""
    if _contains(msg, _BLOCK_DENY):
        return "blocked"
    if not resp.success:
        if _contains(msg, _HARD_DENY):
            return "denied"
        if _contains(msg, _INFRA_DENY):
            return "unavailable"
        return "error"

    # Successful LLM answer: check whether an underlying tool was actually denied.
    data = resp.data if isinstance(resp.data, dict) else {}
    results = data.get("tool_results") if isinstance(data, dict) else None
    if isinstance(results, list):
        for item in results:
            inner = item.get("result") if isinstance(item, dict) else None
            if isinstance(inner, dict) and inner.get("success") is False:
                if _contains(str(inner.get("message", "")), _HARD_DENY):
                    return "denied"
    if _contains(msg, _HARD_DENY):
        return "denied"
    return "success"


def _degraded_message(user: UserContext) -> str:
    caps = capabilities_for(user)
    chips = " · ".join(caps["quick_prompts"][:4])
    return (
        "The AI planner is unavailable right now (no Groq connection), so I could not "
        "interpret that request. I can still answer these directly:\n\n"
        f"{chips}\n\n"
        "Add a valid GROQ_API_KEY to .env to enable free-form requests."
    )


# --------------------------------------------------------------------------- #
# Chat runner with deterministic fallback
# --------------------------------------------------------------------------- #
def _run_chat(user: UserContext, text: str) -> tuple[OrchestratorResponse, bool]:
    """Returns (response, llm_used). Never raises."""
    from orchestrator import orchestrator

    _install_fast_spy()
    _FAST_HIT["hit"] = False
    _FAST_HIT["result"] = None

    try:
        resp = orchestrator.handle(text, user=user)
        fast_answered = _FAST_HIT["hit"]
        if resp.success:
            # Fast-route short-circuits before the client, so it did NOT use the LLM.
            return resp, not fast_answered
        if not _contains(resp.message, _INFRA_DENY):
            # Real business outcome: a denial, guardrail block or clarification.
            return resp, not fast_answered
    except Exception as exc:  # defensive: handle() already catches internally
        resp = OrchestratorResponse(success=False, message=str(exc))

    # The LLM path failed for infrastructure reasons -> deterministic fallback.
    if _FAST_HIT["hit"] and _FAST_HIT["result"] is not None:
        return _FAST_HIT["result"], False
    try:
        fast = orchestrator._fast_route(text, user)
    except Exception:
        fast = None
    if fast is not None:
        return fast, False
    return OrchestratorResponse(success=False, message=_degraded_message(user)), False


def _tools_from(resp: OrchestratorResponse) -> list[dict]:
    data = resp.data if isinstance(resp.data, dict) else {}
    if not isinstance(data, dict):
        return []

    # LLM path: {tool_results: [{tool, result: {success, message}}]}
    results = data.get("tool_results")
    out = []
    if isinstance(results, list):
        for item in results:
            if not isinstance(item, dict):
                continue
            inner = item.get("result") if isinstance(item.get("result"), dict) else {}
            out.append({
                "tool": item.get("tool", "?"),
                "success": bool(inner.get("success")),
                "message": str(inner.get("message") or inner.get("error") or "")[:300],
            })
        return out

    # Deterministic fast-route path: a single tool envelope {ok, tool, data, error}
    if "tool" in data:
        err = data.get("error")
        out.append({
            "tool": str(data.get("tool", "?")),
            "success": bool(data.get("ok")),
            "message": str(err)[:300] if err else "",
        })
    return out


# Messages the backend returns when a tool ran but produced no prose of its own.
_GENERIC_OK = {"operation completed successfully.", "operation completed successfully", "ok", "done"}


def _table(rows: list[dict], limit: int = 20) -> str:
    """Render a list of records as a Markdown table (the UI turns it into HTML)."""
    cols: list[str] = []
    for r in rows[:limit]:
        for k in r:
            if k not in cols:
                cols.append(k)
    cols = cols[:6]
    if not cols:
        return ""

    def cell(v):
        if isinstance(v, bool):
            return "Yes" if v else "No"
        if isinstance(v, float):
            return f"{v:,.2f}"
        if isinstance(v, (dict, list)):
            return "…"
        return str(v).replace("|", "/").replace("\n", " ")

    lines = ["| " + " | ".join(cols) + " |", "|" + "|".join([" --- "] * len(cols)) + "|"]
    for r in rows[:limit]:
        lines.append("| " + " | ".join(cell(r.get(c, "")) for c in cols) + " |")
    if len(rows) > limit:
        lines.append(f"\n_Showing {limit} of {len(rows)} rows._")
    return "\n".join(lines)


# Tool-envelope bookkeeping keys that are not user-facing payload.
_ENVELOPE_KEYS = {"ok", "tool", "error", "verified", "dry_run", "correlation_id"}


def _render_envelope(data) -> str | None:
    """Turn a bare tool payload into something a human can actually read."""
    if isinstance(data, list):
        return _table([r for r in data if isinstance(r, dict)]) or None
    if not isinstance(data, dict):
        return None

    if "data" in data:
        payload = data["data"]
        if payload is None:
            return None                      # nothing to show
        envelope_keys: set = set()
    else:
        payload = data
        envelope_keys = _ENVELOPE_KEYS

    if isinstance(payload, list):
        return _table([r for r in payload if isinstance(r, dict)]) or None
    if not isinstance(payload, dict):
        return None

    parts: list[str] = []
    for key, val in payload.items():
        if key in envelope_keys:
            continue
        if isinstance(val, list) and val and isinstance(val[0], dict):
            table = _table([r for r in val if isinstance(r, dict)])
            if table:
                parts.append(f"**{key.replace('_', ' ').title()}** ({len(val)})\n\n{table}")
            # keep the remaining scalar fields for the summary below
        elif isinstance(val, dict):
            for k2, v2 in val.items():
                if isinstance(v2, (str, int, float, bool)):
                    parts.append(f"**{k2.replace('_', ' ').title()}**: {v2}")
        elif isinstance(val, bool):
            parts.append(f"**{key.replace('_', ' ').title()}**: {'Yes' if val else 'No'}")
        elif isinstance(val, (int, float)):
            parts.append(f"**{key.replace('_', ' ').title()}**: {val:,}" if isinstance(val, int)
                         else f"**{key.replace('_', ' ').title()}**: {val:,.2f}")
        elif isinstance(val, str) and val:
            parts.append(f"**{key.replace('_', ' ').title()}**: {val}")

    if not parts:
        return None
    return "\n\n".join(parts)


def _enrich(resp: OrchestratorResponse) -> OrchestratorResponse:
    """Replace a generic success message with the actual payload, when we have one."""
    if not resp.success:
        return resp
    if (resp.message or "").strip().lower() not in _GENERIC_OK:
        return resp
    rendered = _render_envelope(resp.data)
    if not rendered:
        return resp
    return resp.model_copy(update={"message": rendered})


# --------------------------------------------------------------------------- #
# Schemas
# --------------------------------------------------------------------------- #
class LoginIn(BaseModel):
    employee_id: str = Field(min_length=1, max_length=32)
    email: str = Field(min_length=1, max_length=120)


class TokenIn(BaseModel):
    token: str = Field(min_length=8, max_length=128)


class ChatIn(TokenIn):
    message: str = Field(min_length=1, max_length=1000)


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@app.get("/api/meta")
def meta():
    """Public bootstrap data: departments, demo accounts, app status."""
    import pandas as pd

    depts = []
    path = DATASET_DIR / "departments.csv"
    if path.exists():
        for _, r in pd.read_csv(path).iterrows():
            depts.append({"id": r["department_id"], "name": r["department_name"]})

    demo = []
    if os.getenv("SMARTERP_DEMO_ACCOUNTS", "1").lower() in {"1", "true", "yes"}:
        emp_path = DATASET_DIR / "employees.csv"
        if emp_path.exists():
            df = pd.read_csv(emp_path).fillna("")
            # Publish a small, representative sample (prototype convenience only).
            wanted = ["EMP-001", "EMP-004", "EMP-005", "EMP-007", "EMP-010",
                      "EMP-015", "EMP-020", "EMP-025"]
            for eid in wanted:
                row = df[df.employee_id == eid]
                if row.empty:
                    continue
                r = row.iloc[0]
                demo.append({
                    "employee_id": r["employee_id"],
                    "full_name": r["full_name"],
                    "email": r["email"],
                    "role": r["role"],
                    "department_id": r["department_id"],
                    "department": department_name(r["department_id"]),
                    "role_label": role_label(r["role"]),
                })

    from orchestrator import orchestrator
    return {
        "app": "SmartERP",
        "version": "1.0.0",
        "departments": depts,
        "demo_accounts": demo,
        "tools_registered": len(orchestrator._tool_specs),
        "llm_configured": bool(os.getenv("GROQ_API_KEY", "").strip()),
        "model": os.getenv("GROQ_MODEL", ""),
        "identity_note": "Prototype identity: employees.csv + company email. Not production SSO.",
    }


@app.post("/api/login")
def login(body: LoginIn, request: Request):
    employee_id = (body.employee_id or "").strip().upper()
    email = (body.email or "").strip()
    client = request.client.host if request.client else "unknown"
    key = f"{client}:{employee_id}"

    if _throttled(key):
        return JSONResponse(status_code=429, content={
            "ok": False,
            "error": "Too many sign-in attempts. Please wait a few minutes and try again.",
        })

    try:
        user = authenticate_user(employee_id, email)
    except Exception:
        user = None

    if user is None:
        _record_failure(key)
        return JSONResponse(status_code=401, content={
            "ok": False,
            "error": "No matching active worker found for that Employee ID and company email.",
        })

    try:
        user = resolve_user_context(user)
    except (IdentityError, ValueError) as exc:
        return JSONResponse(status_code=401, content={"ok": False, "error": str(exc)})

    token = secrets.token_urlsafe(32)
    with SESSIONS_LOCK:
        SESSIONS[token] = Session(token, user)

    return {
        "ok": True,
        "token": token,
        "profile": _profile(user),
        "capabilities": capabilities_for(user),
    }


@app.post("/api/logout")
def logout(body: TokenIn):
    with SESSIONS_LOCK:
        SESSIONS.pop(body.token, None)
    return {"ok": True}


@app.get("/api/session")
def session_state(token: str = ""):
    s = _session(token)
    if s is None:
        return JSONResponse(status_code=401, content={"ok": False, "error": "Session expired."})
    user = _trusted_user(s)
    return {
        "ok": True,
        "profile": _profile(user),
        "capabilities": capabilities_for(user),
        "history": s.history,
    }


@app.post("/api/session/reset")
def reset(body: TokenIn):
    s = _session(body.token)
    if s is None:
        return JSONResponse(status_code=401, content={"ok": False, "error": "Session expired."})
    with DATA_LOCK:
        s.history.clear()
    return {"ok": True, "history": []}


@app.post("/api/chat")
def chat(body: ChatIn):
    s = _session(body.token)
    if s is None:
        return JSONResponse(status_code=401, content={"ok": False, "error": "Session expired."})

    text = body.message.strip()
    if not text:
        return JSONResponse(status_code=400, content={"ok": False, "error": "Please type a request."})

    try:
        user = _trusted_user(s)
    except (IdentityError, ValueError) as exc:
        return JSONResponse(status_code=401, content={"ok": False, "error": str(exc)})

    started = time.perf_counter()
    with DATA_LOCK:                      # serialise CSV mutations
        resp, llm_used = _run_chat(user, text)
    elapsed = int((time.perf_counter() - started) * 1000)

    status = _classify(resp, llm_used)
    if status == "success":
        resp = _enrich(resp)          # show the payload, not "Operation completed successfully."
    payload = {
        "ok": True,
        "status": status,
        "message": resp.message,
        "department": resp.department,
        "data": _public_data(resp.data),
        "tools": _tools_from(resp),
        "llm": llm_used and status not in {"unavailable"},
        "elapsed_ms": elapsed,
        "role": user.role,
        "department_id": user.department_id,
    }
    if status == "denied":
        payload["hint"] = denied_hint(user)

    with DATA_LOCK:
        s.history.append({"role": "user", "content": text})
        s.history.append({"role": "assistant", "content": resp.message,
                          "status": status, "tools": payload["tools"],
                          "elapsed_ms": elapsed, "llm": payload["llm"]})
        del s.history[:-80]

    return payload


@app.get("/api/analytics")
def analytics(token: str = ""):
    s = _session(token)
    if s is None:
        return JSONResponse(status_code=401, content={"ok": False, "error": "Session expired."})
    try:
        user = _trusted_user(s)
    except (IdentityError, ValueError) as exc:
        return JSONResponse(status_code=401, content={"ok": False, "error": str(exc)})
    try:
        return {"ok": True, **build_analytics(user)}
    except Exception as exc:
        return JSONResponse(status_code=500, content={
            "ok": False, "error": f"Analytics unavailable: {type(exc).__name__}"})


# --------------------------------------------------------------------------- #
# Payload shaping
# --------------------------------------------------------------------------- #
def _profile(user: UserContext) -> dict:
    full_name = ""
    try:
        import pandas as pd
        path = DATASET_DIR / "employees.csv"
        if path.exists():
            df = pd.read_csv(path).fillna("")
            row = df[df.employee_id == user.employee_id]
            if not row.empty:
                full_name = str(row.iloc[0]["full_name"])
    except Exception:
        full_name = ""
    return {
        "employee_id": user.employee_id,
        "full_name": full_name or user.employee_id,
        "role": user.role,
        "role_label": role_label(user.role),
        "department_id": user.department_id,
        "department": department_name(user.department_id),
    }


def _public_data(data):
    """Trim tool payloads for the client; drop anything that is not JSON-friendly."""
    if data is None:
        return None
    if not isinstance(data, dict):
        return data
    out = {k: v for k, v in data.items() if k != "tool_results"}
    return out


# --------------------------------------------------------------------------- #
# Static hosting
# --------------------------------------------------------------------------- #
@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def main() -> None:
    import uvicorn
    host = os.getenv("SMARTERP_GUI_HOST", "127.0.0.1")
    port = int(os.getenv("SMARTERP_GUI_PORT", "8000"))
    print(f"\n  SmartERP GUI  ->  http://{host}:{port}")
    print(f"  dataset      ->  {DATASET_DIR}")
    print(f"  root         ->  {ROOT_DIR}\n")
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
