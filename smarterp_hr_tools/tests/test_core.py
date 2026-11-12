"""Behaviour shared by ALL tools: envelope, caller check, RBAC, validation, audit, rollback."""
import json
import sqlite3

import pytest

from conftest import EMPLOYEE, HR_MANAGER
from helpers import ENVELOPE_KEYS, err, fields_in_error, ok
from smarterp_hr import TOOLS, tool_catalog

MANAGER_ONLY = [n for n, f in TOOLS.items() if tuple(f.roles) == ("manager",)]


def test_all_14_tools_registered():
    assert len(TOOLS) == 14
    expected = {"get_employee", "get_supplier", "get_purchase_order_status", "get_payroll_summary",
                "update_employee", "assign_department", "update_order_status", "generate_hr_report",
                "create_employee", "calculate_attendance_summary", "submit_leave_request",
                "calculate_payroll", "calculate_performance_metrics", "analyze_workforce_capacity"}
    assert set(TOOLS) == expected


def test_every_tool_exposes_input_and_output_schema():
    for entry in tool_catalog():
        assert entry["input_schema"]["type"] == "object", entry["name"]
        assert entry["allowed_roles"]
    for f in TOOLS.values():
        assert "status" in f.output_schema["properties"]
        json.dumps(f.input_schema)                         # serialisable for the LLM


@pytest.mark.parametrize("name", list(TOOLS))
@pytest.mark.parametrize("bad_ctx", [None, {}, {"user_id": "EMP-001"},
                                     {"user_id": "bob", "role": "manager", "department_id": "DPT-01"},
                                     {"user_id": "EMP-001", "role": "admin", "department_id": "DPT-01"}])
def test_unverified_caller_is_rejected(db, name, bad_ctx):
    err(TOOLS[name](db, bad_ctx), "UNVERIFIED_CALLER")


@pytest.mark.parametrize("name", MANAGER_ONLY)
def test_employee_cannot_use_manager_only_tools(db, ctx, name):
    r = TOOLS[name](db, ctx(EMPLOYEE))
    err(r, "PERMISSION_DENIED")
    assert r["details"]["allowed_roles"] == ["manager"]


def test_envelope_shape_on_success_and_error(db, ctx):
    good = TOOLS["get_employee"](db, ctx(HR_MANAGER), employee_id="EMP-001")
    bad = TOOLS["get_employee"](db, ctx(HR_MANAGER), employee_id="nope")
    assert set(good) == ENVELOPE_KEYS and set(bad) == ENVELOPE_KEYS
    json.dumps(good); json.dumps(bad)                      # plain JSON-safe dicts


def test_payload_dict_and_kwargs_styles_are_equivalent(db, ctx):
    a = TOOLS["get_employee"](db, ctx(HR_MANAGER), {"employee_id": "EMP-003"})
    b = TOOLS["get_employee"](db, ctx(HR_MANAGER), employee_id="EMP-003")
    assert a["data"] == b["data"]


def test_unknown_input_field_is_rejected(db, ctx):
    r = TOOLS["get_employee"](db, ctx(HR_MANAGER), employee_id="EMP-001", salary=1)
    err(r, "VALIDATION_ERROR")
    assert "salary" in fields_in_error(r)


def test_correlation_id_is_propagated(db, ctx):
    r = TOOLS["get_employee"](db, ctx(HR_MANAGER, correlation_id="corr-abc"), employee_id="EMP-001")
    assert r["correlation_id"] == "corr-abc"


# ------------------------------------------------------------------ audit
def _last_audit(db, tool):
    return db.one("SELECT * FROM audit_events WHERE tool = ? ORDER BY rowid DESC", (tool,))


def test_audit_written_for_success_denied_and_validation_error(db, ctx):
    TOOLS["get_employee"](db, ctx(HR_MANAGER, "corr-1"), employee_id="EMP-001")
    a = _last_audit(db, "get_employee")
    assert (a["outcome"], a["actor"], a["correlation_id"]) == ("success", HR_MANAGER, "corr-1")

    TOOLS["create_employee"](db, ctx(EMPLOYEE, "corr-2"))
    a = _last_audit(db, "create_employee")
    assert a["outcome"] == "denied" and a["actor"] == EMPLOYEE

    TOOLS["get_employee"](db, ctx(HR_MANAGER, "corr-3"), employee_id="bad")
    a = _last_audit(db, "get_employee")
    assert a["outcome"] == "failure" and "VALIDATION_ERROR" in a["action"]


def test_audit_event_has_dataset_columns(db, ctx):
    TOOLS["get_employee"](db, ctx(HR_MANAGER), employee_id="EMP-001")
    a = _last_audit(db, "get_employee")
    for col in ("event_id", "correlation_id", "actor", "agent", "tool", "action",
                "timestamp", "outcome"):
        assert a[col]


def test_audit_failure_never_breaks_the_tool(db, ctx):
    db.conn.execute("DROP TABLE audit_events")
    ok(TOOLS["get_employee"](db, ctx(HR_MANAGER), employee_id="EMP-001"))


# ------------------------------------------------------------------ error handling / rollback
def test_database_error_is_caught(db, ctx):
    caller = ctx(HR_MANAGER)                              # build before breaking the DB
    db.conn.execute("DROP TABLE employees")
    err(TOOLS["get_employee"](db, caller, employee_id="EMP-001"), "DB_ERROR")


def test_unexpected_exception_becomes_internal_error_without_leaking(db, ctx, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("secret internal detail")
    monkeypatch.setattr("smarterp_hr.tools.employees.get_employee_or_raise", boom)
    r = err(TOOLS["get_employee"](db, ctx(HR_MANAGER), employee_id="EMP-001"), "INTERNAL_ERROR")
    assert "secret" not in json.dumps(r)


def test_failed_write_is_rolled_back(db, ctx):
    db.conn.execute("DROP TABLE leave_balances")          # 2nd insert in create_employee will fail
    before = db.one("SELECT COUNT(*) AS n FROM employees")["n"]
    r = TOOLS["create_employee"](db, ctx(HR_MANAGER), full_name="Test User",
                                 email="t@company.com", department_id="DPT-01",
                                 hire_date="2026-01-01")
    err(r, "DB_ERROR")
    assert db.one("SELECT COUNT(*) AS n FROM employees")["n"] == before   # nothing half-saved
