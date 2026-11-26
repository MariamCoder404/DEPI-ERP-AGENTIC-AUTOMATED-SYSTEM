import pytest

from conftest import EMPLOYEE, EMPLOYEE_2, HR_MANAGER, SALES_APPROVER
from helpers import err, fields_in_error, ok
from smarterp_hr import TOOLS

get_employee, create_employee = TOOLS["get_employee"], TOOLS["create_employee"]
update_employee, assign_department = TOOLS["update_employee"], TOOLS["assign_department"]

NEW = dict(full_name="Test User", email="test.user@company.com", department_id="DPT-01",
           role="employee", hire_date="2026-11-01")


# ============================================================ get_employee
class TestGetEmployee:
    def test_by_id_full_view_for_manager(self, db, ctx):
        d = ok(get_employee(db, ctx(HR_MANAGER), employee_id="EMP-001"))
        assert d["view"] == "full"
        assert d["employee"]["email"] == "employee001@company.com"
        assert d["employee"]["department_name"]

    def test_id_is_normalised(self, db, ctx):
        assert ok(get_employee(db, ctx(HR_MANAGER), employee_id=" emp-001 "))["employee"]["employee_id"] == "EMP-001"

    def test_by_email_case_insensitive(self, db, ctx):
        d = ok(get_employee(db, ctx(HR_MANAGER), email="EMPLOYEE002@Company.com"))
        assert d["employee"]["employee_id"] == "EMP-002"

    def test_employee_sees_own_full_record(self, db, ctx):
        assert ok(get_employee(db, ctx(EMPLOYEE), employee_id=EMPLOYEE))["view"] == "full"

    def test_employee_sees_only_public_view_of_others(self, db, ctx):
        d = ok(get_employee(db, ctx(EMPLOYEE), employee_id=EMPLOYEE_2))
        assert d["view"] == "public"
        assert "email" not in d["employee"] and "role" not in d["employee"]

    def test_approver_gets_full_view(self, db, ctx):
        assert ok(get_employee(db, ctx(SALES_APPROVER), employee_id="EMP-001"))["view"] == "full"

    def test_not_found(self, db, ctx):
        err(get_employee(db, ctx(HR_MANAGER), employee_id="EMP-999"), "NOT_FOUND")
        err(get_employee(db, ctx(HR_MANAGER), email="ghost@company.com"), "NOT_FOUND")

    @pytest.mark.parametrize("kw", [{}, {"employee_id": "EMP-001", "email": "a@b.co"}])
    def test_exactly_one_identifier_required(self, db, ctx, kw):
        err(get_employee(db, ctx(HR_MANAGER), **kw), "VALIDATION_ERROR")

    @pytest.mark.parametrize("bad", ["EMP1", "001", "EMP-0001", "'; DROP TABLE employees;--", "", 5])
    def test_bad_id_format(self, db, ctx, bad):
        r = err(get_employee(db, ctx(HR_MANAGER), employee_id=bad), "VALIDATION_ERROR")
        assert "employee_id" in fields_in_error(r)

    def test_bad_email_format(self, db, ctx):
        err(get_employee(db, ctx(HR_MANAGER), email="not-an-email"), "VALIDATION_ERROR")

    def test_inactive_employee_returns_warning(self, db, ctx):
        db.execute("UPDATE employees SET active = 0 WHERE employee_id = 'EMP-003'")
        r = get_employee(db, ctx(HR_MANAGER), employee_id="EMP-003")
        assert ok(r)["employee"]["active"] is False
        assert r["warnings"]

    def test_evidence_points_to_source_record(self, db, ctx):
        assert get_employee(db, ctx(HR_MANAGER), employee_id="EMP-001")["evidence"] == ["employees:EMP-001"]


# ============================================================ create_employee
class TestCreateEmployee:
    def test_success_creates_employee_and_leave_balances(self, db, ctx):
        n = db.one("SELECT COUNT(*) AS n FROM employees")["n"]
        d = ok(create_employee(db, ctx(HR_MANAGER), **NEW))
        assert d["employee"]["employee_id"] == f"EMP-{n + 1:03d}"
        assert d["employee"]["active"] is True
        bal = db.one("SELECT * FROM leave_balances WHERE employee_id = ?", (d["employee"]["employee_id"],))
        assert bal["annual_leave_balance"] == 21 and bal["sick_leave_balance"] == 15

    def test_created_employee_is_retrievable(self, db, ctx):
        eid = ok(create_employee(db, ctx(HR_MANAGER), **NEW))["employee"]["employee_id"]
        assert ok(get_employee(db, ctx(HR_MANAGER), email=NEW["email"]))["employee"]["employee_id"] == eid

    def test_email_is_lowercased(self, db, ctx):
        d = ok(create_employee(db, ctx(HR_MANAGER), **{**NEW, "email": "Test.USER@Company.com"}))
        assert d["employee"]["email"] == "test.user@company.com"

    def test_duplicate_email(self, db, ctx):
        err(create_employee(db, ctx(HR_MANAGER), **{**NEW, "email": "employee001@company.com"}),
            "DUPLICATE_RECORD")

    def test_unknown_department(self, db, ctx):
        err(create_employee(db, ctx(HR_MANAGER), **{**NEW, "department_id": "DPT-99"}), "NOT_FOUND")

    @pytest.mark.parametrize("field,value", [
        ("full_name", "A"), ("full_name", "x" * 101), ("email", "bad"), ("department_id", "SALES"),
        ("role", "ceo"), ("hire_date", "01/02/2024"), ("hire_date", "2026-02-30"), ("hire_date", 20240101),
        ("hire_date", "2027-01-01")])      # last = future date (today is 2026-11-10)
    def test_invalid_inputs(self, db, ctx, field, value):
        r = err(create_employee(db, ctx(HR_MANAGER), **{**NEW, field: value}), "VALIDATION_ERROR")
        assert r["details"]

    def test_missing_required_fields(self, db, ctx):
        r = err(create_employee(db, ctx(HR_MANAGER), full_name="Only Name"), "VALIDATION_ERROR")
        assert {"email", "department_id", "hire_date"} <= fields_in_error(r)

    def test_failed_creation_does_not_consume_an_id(self, db, ctx):
        create_employee(db, ctx(HR_MANAGER), **{**NEW, "department_id": "DPT-99"})
        a = ok(create_employee(db, ctx(HR_MANAGER), **NEW))["employee"]["employee_id"]
        assert a == "EMP-026"


# ============================================================ update_employee
class TestUpdateEmployee:
    def test_update_name_returns_diff(self, db, ctx):
        d = ok(update_employee(db, ctx(HR_MANAGER), employee_id="EMP-001", full_name="Renamed Person"))
        assert d["changed"] and d["changes"]["full_name"] == {"old": "Employee 001", "new": "Renamed Person"}
        assert db.one("SELECT full_name FROM employees WHERE employee_id='EMP-001'")["full_name"] == "Renamed Person"

    def test_no_change_is_a_noop(self, db, ctx):
        d = ok(update_employee(db, ctx(HR_MANAGER), employee_id="EMP-001", role="employee"))
        assert d["changed"] is False and d["changes"] == {}

    def test_promote_and_deactivate(self, db, ctx):
        ok(update_employee(db, ctx(HR_MANAGER), employee_id="EMP-001", role="manager", active=False))
        row = db.one("SELECT role, active FROM employees WHERE employee_id='EMP-001'")
        assert (row["role"], row["active"]) == ("manager", 0)

    def test_inactive_employee_cannot_be_edited_but_can_be_reactivated(self, db, ctx):
        db.execute("UPDATE employees SET active = 0 WHERE employee_id = 'EMP-001'")
        err(update_employee(db, ctx(HR_MANAGER), employee_id="EMP-001", full_name="Nope Nope"),
            "EMPLOYEE_INACTIVE")
        d = ok(update_employee(db, ctx(HR_MANAGER), employee_id="EMP-001", active=True))
        assert d["employee"]["active"] is True

    def test_cannot_deactivate_self(self, db, ctx):
        err(update_employee(db, ctx(HR_MANAGER), employee_id=HR_MANAGER, active=False), "PERMISSION_DENIED")

    def test_duplicate_email(self, db, ctx):
        err(update_employee(db, ctx(HR_MANAGER), employee_id="EMP-001", email="employee002@company.com"),
            "DUPLICATE_RECORD")

    def test_not_found(self, db, ctx):
        err(update_employee(db, ctx(HR_MANAGER), employee_id="EMP-999", full_name="Ghost Name"), "NOT_FOUND")

    def test_requires_at_least_one_field(self, db, ctx):
        err(update_employee(db, ctx(HR_MANAGER), employee_id="EMP-001"), "VALIDATION_ERROR")

    def test_department_change_is_not_allowed_here(self, db, ctx):
        err(update_employee(db, ctx(HR_MANAGER), employee_id="EMP-001", department_id="DPT-02"),
            "VALIDATION_ERROR")

    def test_approver_cannot_update(self, db, ctx):
        err(update_employee(db, ctx(SALES_APPROVER), employee_id="EMP-001", full_name="Nope Nope"),
            "PERMISSION_DENIED")

    def test_audit_records_update(self, db, ctx):
        update_employee(db, ctx(HR_MANAGER), employee_id="EMP-001", full_name="Renamed Person")
        a = db.one("SELECT * FROM audit_events WHERE tool='update_employee' ORDER BY rowid DESC")
        assert (a["action"], a["outcome"]) == ("update", "success")


# ============================================================ assign_department
class TestAssignDepartment:
    def test_success(self, db, ctx):
        old = db.one("SELECT department_id FROM employees WHERE employee_id='EMP-001'")["department_id"]
        target = "DPT-06" if old != "DPT-06" else "DPT-01"
        d = ok(assign_department(db, ctx(HR_MANAGER), employee_id="EMP-001", department_id=target,
                                 reason="reorg"))
        assert d["changed"] and d["old_department_id"] == old and d["new_department_id"] == target
        assert db.one("SELECT department_id FROM employees WHERE employee_id='EMP-001'")["department_id"] == target

    def test_same_department_is_noop(self, db, ctx):
        cur = db.one("SELECT department_id FROM employees WHERE employee_id='EMP-001'")["department_id"]
        assert ok(assign_department(db, ctx(HR_MANAGER), employee_id="EMP-001", department_id=cur))["changed"] is False

    def test_unknown_department_and_employee(self, db, ctx):
        err(assign_department(db, ctx(HR_MANAGER), employee_id="EMP-001", department_id="DPT-99"), "NOT_FOUND")
        err(assign_department(db, ctx(HR_MANAGER), employee_id="EMP-999", department_id="DPT-01"), "NOT_FOUND")

    def test_inactive_employee(self, db, ctx):
        db.execute("UPDATE employees SET active = 0 WHERE employee_id = 'EMP-001'")
        err(assign_department(db, ctx(HR_MANAGER), employee_id="EMP-001", department_id="DPT-06"),
            "EMPLOYEE_INACTIVE")

    @pytest.mark.parametrize("dept", ["06", "DPT-6", "dpt_06", ""])
    def test_bad_department_format(self, db, ctx, dept):
        err(assign_department(db, ctx(HR_MANAGER), employee_id="EMP-001", department_id=dept), "VALIDATION_ERROR")

    def test_reason_too_long(self, db, ctx):
        err(assign_department(db, ctx(HR_MANAGER), employee_id="EMP-001", department_id="DPT-06",
                              reason="x" * 301), "VALIDATION_ERROR")

    def test_employee_role_denied_and_data_unchanged(self, db, ctx):
        before = db.one("SELECT department_id FROM employees WHERE employee_id='EMP-002'")
        err(assign_department(db, ctx(EMPLOYEE), employee_id="EMP-002", department_id="DPT-06"),
            "PERMISSION_DENIED")
        assert db.one("SELECT department_id FROM employees WHERE employee_id='EMP-002'") == before
