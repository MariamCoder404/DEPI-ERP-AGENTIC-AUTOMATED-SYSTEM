import shutil
from types import SimpleNamespace

import pytest

from app import config
from app.auth import authenticate
from app.storage import CsvStore
from app.tools import build_registry


@pytest.fixture
def env(tmp_path):
    """Fresh copy of the seed data for every test, so write tests never affect each other."""
    data = tmp_path / "data"
    shutil.copytree(config.SEED_DIR, data)
    store = CsvStore(data)
    registry = build_registry(store, tmp_path / "reports")

    def login(emp_id):
        return authenticate(store, emp_id, f"employee{emp_id[-3:]}@company.com")

    def run(tool, caller, **args):
        return registry.execute(tool, args, login(caller) if isinstance(caller, str) else caller, "test-corr")

    return SimpleNamespace(store=store, registry=registry, login=login, run=run, reports=tmp_path / "reports")


# Demo users (see employees.csv): EMP-001 employee (Sales) | EMP-005 HR manager | EMP-007 approver (Sales)
# EMP-010 manager Finance | EMP-020 manager Procurement | EMP-014 approver
