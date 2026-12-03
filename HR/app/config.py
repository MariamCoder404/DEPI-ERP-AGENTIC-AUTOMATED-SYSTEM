"""Central settings + tiny .env loader (no extra dependency)."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(BASE_DIR / ".env")

DATA_DIR = Path(os.getenv("SMARTERP_DATA_DIR", BASE_DIR.parent / "dataset"))
SEED_DIR = BASE_DIR.parent / "dataset"
REPORTS_DIR = Path(os.getenv("ERP_REPORTS_DIR", BASE_DIR / "output" / "reports"))

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")

AGENT_NAME = "Employee Management Agent"
HR_DEPARTMENT_ID = "DPT-05"        # Human Resources (see departments.csv)
PROCUREMENT_DEPARTMENT_ID = "DPT-02"

MAX_PROMPT_CHARS = 1000
MAX_AGENT_STEPS = 4                # max LLM <-> tool round trips per user message
MAX_LIST_RESULTS = 20
HISTORY_TURNS = 4                  # past user/assistant turns sent back to the LLM
