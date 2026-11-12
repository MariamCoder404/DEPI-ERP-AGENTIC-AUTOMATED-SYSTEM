"""One place that wires everything together: .env -> DB -> LLM (if configured) -> HR agent + stubs -> Orchestrator."""
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from smarterp_hr import Database

from .employee_agent import EmployeeManagementAgent
from .env import PROJECT_ROOT, load_env
from .llm import LLMError, OpenAICompatibleClient
from .orchestrator import Orchestrator
from .stubs import default_stubs


@dataclass
class App:
    orchestrator: Orchestrator
    db: Database
    agent: EmployeeManagementAgent
    llm: Optional[OpenAICompatibleClient]
    llm_status: str            # human-readable: which model, or why the LLM is off
    env_file: Optional[Path]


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


def build_app(data_dir=None, *, use_llm: bool = True, env_path=None) -> App:
    env_file = load_env(env_path)
    db = Database.from_csv_dir(data_dir or PROJECT_ROOT / "data")
    llm, status = make_llm() if use_llm else (None, "disabled (--no-llm)")
    agent = EmployeeManagementAgent(db, llm, summarize=llm is not None and _flag("LLM_SUMMARIZE", True))
    orch = Orchestrator(default_stubs(), db=db)
    orch.register(agent)
    return App(orch, db, agent, llm, status, env_file)
