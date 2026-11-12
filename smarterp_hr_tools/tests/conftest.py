import os
import pathlib

import pytest

from smarterp_hr import CallerContext, Database

DATA = pathlib.Path(os.environ.get("SMARTERP_DATA_DIR",
                                   pathlib.Path(__file__).resolve().parent.parent / "data"))


@pytest.fixture(scope="session")
def _template():
    return Database.from_csv_dir(DATA)          # loaded once...


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch):
    monkeypatch.setenv("SMARTERP_TODAY", "2026-11-10")   # deterministic clock


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch):
    """Tests never read your real .env / shell key (and so never call a real LLM)."""
    monkeypatch.setenv("SMARTERP_NO_DOTENV", "1")
    for k in ("LLM_API_KEY", "GROQ_API_KEY", "XAI_API_KEY", "LLM_MODEL", "LLM_BASE_URL", "LLM_USER_SUFFIX",
              "LLM_SUMMARIZE", "LLM_TIMEOUT"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def db(_template):
    return _template.clone()                    # ...but every test gets its own fresh copy


@pytest.fixture
def ctx(db):
    """ctx("EMP-005") -> verified CallerContext built from the real employee row."""
    def make(emp_id: str, correlation_id: str = None):
        row = db.one("SELECT role, department_id FROM employees WHERE employee_id = ?", (emp_id,))
        kw = dict(user_id=emp_id, role=row["role"], department_id=row["department_id"])
        if correlation_id:
            kw["correlation_id"] = correlation_id
        return CallerContext(**kw)
    return make


# Roles in the dataset (see employees.csv)
HR_MANAGER = "EMP-005"      # manager,  DPT-05 Human Resources
PROC_MANAGER = "EMP-020"    # manager,  DPT-02 Procurement
SALES_APPROVER = "EMP-007"  # approver, DPT-01 Sales
PROC_APPROVER = "EMP-014"   # approver, DPT-02 Procurement
EMPLOYEE = "EMP-001"        # employee
EMPLOYEE_2 = "EMP-002"      # employee
