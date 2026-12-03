"""One place that wires everything together: .env -> DB -> LLM (if configured) -> HR agent + stubs -> Orchestrator."""
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from shared.hr_support.hr import Database

from .employee_agent import EmployeeManagementAgent
from .env import PROJECT_ROOT, load_env
from .llm import LLMError, OpenAICompatibleClient
from .orchestrator import Orchestrator
from .stubs import default_stubs

_REPO_ROOT = PROJECT_ROOT.parent
if (_REPO_ROOT / "abdelrahman").is_dir() and str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# Stable default persistent audit DB path (independent of current working directory).
DEFAULT_AUDIT_DB_PATH = (PROJECT_ROOT / "data" / "audit_events.db").resolve()


def resolve_audit_db_path(audit_db_path=None) -> Path:
    """Resolve a stable, persistent SQLite audit database path."""
    raw = audit_db_path if audit_db_path is not None else os.environ.get("SMARTERP_AUDIT_DB")
    if raw is not None and str(raw).strip():
        raw_str = str(raw).strip()
        if raw_str == ":memory:":
            raise ValueError("Persistent audit DB path cannot be ':memory:'.")
        candidate = Path(raw_str).expanduser()
        return candidate.resolve() if candidate.is_absolute() else (_REPO_ROOT / candidate).resolve()
    return DEFAULT_AUDIT_DB_PATH


@dataclass
class App:
    orchestrator: Orchestrator
    db: Database
    agent: EmployeeManagementAgent
    llm: Optional[OpenAICompatibleClient]
    llm_status: str            # human-readable: which model, or why the LLM is off
    env_file: Optional[Path]
    audit_sink: Optional[object] = None


def make_llm():
    """(client, status_text). Never raises: no/invalid config just means 'rule-based mode'."""
    try:
        c = OpenAICompatibleClient.from_env()
        return c, f"{c.model} @ {c.base_url}"
    except LLMError as e:
        return None, str(e)


def _flag(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None or not v.strip() else v.strip().lower() in ("1", "true", "yes", "on")


def build_app(data_dir=None, *, use_llm: bool = True, env_path=None, audit_db_path=None) -> App:
    env_file = load_env(env_path)
    # The integrated SmartERP keeps its canonical CSV files in ../dataset.
    # Prefer an explicitly supplied directory, then the standalone agent's data/,
    # and finally the integrated project's dataset/ directory.
    if data_dir is None:
        standalone_data = PROJECT_ROOT / "data"
        integrated_dataset = PROJECT_ROOT / "dataset"
        data_dir = standalone_data if standalone_data.is_dir() else integrated_dataset
    db = Database.from_csv_dir(data_dir)
    llm, status = make_llm() if use_llm else (None, "disabled (--no-llm)")
    agent = EmployeeManagementAgent(db, llm, summarize=llm is not None and _flag("LLM_SUMMARIZE", True))
    from abdelrahman.milestone_3.knowledge_agent import KnowledgeDocumentAgent
    from abdelrahman.milestone_4.sqlite_audit_sink import SQLiteAuditSink

    resolved_audit_db = resolve_audit_db_path(audit_db_path)
    resolved_audit_db.parent.mkdir(parents=True, exist_ok=True)
    audit_sink = SQLiteAuditSink(resolved_audit_db)

    orch = Orchestrator(default_stubs(), db=db, audit_sink=audit_sink)
    orch.register(agent)
    orch.register(KnowledgeDocumentAgent(audit_sink=audit_sink))
    return App(orch, db, agent, llm, status, env_file, audit_sink=audit_sink)
