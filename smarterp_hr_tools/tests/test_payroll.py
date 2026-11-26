import pytest

from conftest import EMPLOYEE, EMPLOYEE_2, HR_MANAGER, SALES_APPROVER
from helpers import err, fields_in_error, ok
from smarterp_hr import TOOLS

summary, calc = TOOLS["get_payroll_summary"], TOOLS["calculate_payroll"]


class TestGetPayrollSummary:
    def test_employee_sees_own_payroll_by_default(self, db, ctx):
        d = ok(summary(db, ctx(EMPLOYEE)))
        assert d["scope"] == "employee" and d["payroll"]["employee_id"] == EMPLOYEE
        assert d["payroll"]["net_pay"] == 12240.0

    def test_employee_cannot_see_others_or_aggregates(self, db, ctx):
        err(summary(db, ctx(EMPLOYEE), employee_id=EMPLOYEE_2), "PERMISSION_DENIED")
        err(summary(db, ctx(EMPLOYEE), department_id="DPT-01"), "PERMISSION_DENIED")

    def test_approver_is_treated_like_employee(self, db, ctx):
        err(summary(db, ctx(SALES_APPROVER), employee_id=EMPLOYEE), "PERMISSION_DENIED")
        assert ok(summary(db, ctx(SALES_APPROVER)))["payroll"]["employee_id"] == SALES_APPROVER

    def test_manager_sees_any_employee(self, db, ctx):
        assert ok(summary(db, ctx(HR_MANAGER), employee_id="EMP-002", pay_period="2026-10"))["payroll"]["employee_id"] == "EMP-002"

    def test_company_summary_matches_raw_data(self, db, ctx):
        d = ok(summary(db, ctx(HR_MANAGER)))
        raw = db.one("SELECT COUNT(*) n, SUM(net_pay) t, SUM(base_salary) b FROM payroll WHERE pay_period='2026-10'")
        s = d["summary"]
        assert d["scope"] == "company" and s["employee_count"] == raw["n"] == 25
        assert s["total_net_pay"] == round(raw["t"], 2) and s["total_base_salary"] == round(raw["b"], 2)
        assert sum(x["employee_count"] for x in d["by_department"]) == 25
        assert s["status_breakdown"] == {"paid": 25}

    def test_department_summary(self, db, ctx):
        d = ok(summary(db, ctx(HR_MANAGER), department_id="DPT-05"))
        n = db.one("SELECT COUNT(*) n FROM employees WHERE department_id='DPT-05'")["n"]
        assert d["scope"] == "department" and d["summary"]["employee_count"] == n

    def test_data_invariant_net_equals_base_plus_allowances_minus_deductions(self, db):
        bad = db.query("SELECT * FROM payroll WHERE abs(base_salary + allowances - deductions - net_pay) > 0.01")
        assert bad == []

    def test_unknown_period_and_employee(self, db, ctx):
        err(summary(db, ctx(HR_MANAGER), pay_period="2020-01"), "PAYROLL_NOT_FOUND")
        err(summary(db, ctx(HR_MANAGER), employee_id="EMP-001", pay_period="2020-01"), "PAYROLL_NOT_FOUND")
        err(summary(db, ctx(HR_MANAGER), employee_id="EMP-999"), "NOT_FOUND")
        err(summary(db, ctx(HR_MANAGER), department_id="DPT-99"), "NOT_FOUND")

    @pytest.mark.parametrize("bad", ["2026-13", "2026-1", "26-10", "October", "2026/10", 202610])
    def test_bad_period(self, db, ctx, bad):
        r = err(summary(db, ctx(HR_MANAGER), pay_period=bad), "VALIDATION_ERROR")
        assert "pay_period" in fields_in_error(r)


class TestCalculatePayroll:
    def test_dry_run_reproduces_existing_payroll_rules(self, db, ctx):
        d = ok(calc(db, ctx(HR_MANAGER), employee_id="EMP-001", pay_period="2026-10"))
        assert (d["base_salary"], d["allowances"], d["deductions"], d["net_pay"]) == (12000, 1200, 960, 12240)
        assert d["persisted"] is False and d["status"] == "dry_run"

    def test_formula_matches_every_stored_row(self, db, ctx):
        for row in db.query("SELECT * FROM payroll"):
            d = ok(calc(db, ctx(HR_MANAGER), employee_id=row["employee_id"], pay_period="2026-10"))
            assert d["net_pay"] == pytest.approx(row["net_pay"], abs=0.01), row["employee_id"]

    def test_dry_run_writes_nothing(self, db, ctx):
        calc(db, ctx(HR_MANAGER), employee_id="EMP-001", pay_period="2026-11")
        assert db.one("SELECT 1 FROM payroll WHERE pay_period='2026-11'") is None

    def test_persist_new_period(self, db, ctx):
        d = ok(calc(db, ctx(HR_MANAGER), employee_id="EMP-001", pay_period="2026-11", persist=True))
        row = db.one("SELECT * FROM payroll WHERE employee_id='EMP-001' AND pay_period='2026-11'")
        assert d["persisted"] and row["status"] == "calculated" and row["net_pay"] == 12240.0

    def test_bonus_and_extra_deductions(self, db, ctx):
        d = ok(calc(db, ctx(HR_MANAGER), employee_id="EMP-001", pay_period="2026-11",
                    bonus=500, extra_deductions=100.5))
        assert d["allowances"] == 1700 and d["deductions"] == 1060.5 and d["net_pay"] == 12639.5

    def test_base_salary_override(self, db, ctx):
        assert ok(calc(db, ctx(HR_MANAGER), employee_id="EMP-001", pay_period="2026-11",
                       base_salary=10000))["net_pay"] == 10200.0

    def test_rounding_is_two_decimals(self, db, ctx):
        d = ok(calc(db, ctx(HR_MANAGER), employee_id="EMP-001", pay_period="2026-11", base_salary=10000.555))
        assert d["base_salary"] == 10000.56 and round(d["net_pay"], 2) == d["net_pay"]

    def test_cannot_overwrite_paid_payroll(self, db, ctx):
        err(calc(db, ctx(HR_MANAGER), employee_id="EMP-001", pay_period="2026-10", persist=True),
            "PAYROLL_ALREADY_PAID")
        assert db.one("SELECT status FROM payroll WHERE employee_id='EMP-001' AND pay_period='2026-10'")["status"] == "paid"

    def test_recalculating_unpaid_row_updates_it(self, db, ctx):
        calc(db, ctx(HR_MANAGER), employee_id="EMP-001", pay_period="2026-11", persist=True)
        ok(calc(db, ctx(HR_MANAGER), employee_id="EMP-001", pay_period="2026-11", bonus=1000, persist=True))
        rows = db.query("SELECT * FROM payroll WHERE employee_id='EMP-001' AND pay_period='2026-11'")
        assert len(rows) == 1 and rows[0]["net_pay"] == 13240.0

    def test_future_period(self, db, ctx):
        err(calc(db, ctx(HR_MANAGER), employee_id="EMP-001", pay_period="2026-12"), "INVALID_PERIOD")

    def test_new_employee_without_history_needs_base_salary(self, db, ctx):
        new = ok(TOOLS["create_employee"](db, ctx(HR_MANAGER), full_name="New Hire", email="new@company.com",
                                          department_id="DPT-01", hire_date="2026-11-01"))["employee"]["employee_id"]
        err(calc(db, ctx(HR_MANAGER), employee_id=new, pay_period="2026-11"), "BASE_SALARY_UNKNOWN")
        assert ok(calc(db, ctx(HR_MANAGER), employee_id=new, pay_period="2026-11", base_salary=9000))["net_pay"] == 9180.0

    def test_inactive_and_unknown_employee(self, db, ctx):
        db.execute("UPDATE employees SET active = 0 WHERE employee_id = 'EMP-001'")
        err(calc(db, ctx(HR_MANAGER), employee_id="EMP-001", pay_period="2026-11"), "EMPLOYEE_INACTIVE")
        err(calc(db, ctx(HR_MANAGER), employee_id="EMP-999", pay_period="2026-11"), "NOT_FOUND")

    @pytest.mark.parametrize("kw", [{"bonus": -1}, {"extra_deductions": -5}, {"base_salary": 0},
                                    {"base_salary": -100}, {"bonus": "lots"}, {"persist": "yes please"}])
    def test_invalid_numbers(self, db, ctx, kw):
        err(calc(db, ctx(HR_MANAGER), employee_id="EMP-001", pay_period="2026-11", **kw), "VALIDATION_ERROR")

    def test_negative_net_is_rejected(self, db, ctx):
        err(calc(db, ctx(HR_MANAGER), employee_id="EMP-001", pay_period="2026-11", extra_deductions=999999),
            "VALIDATION_ERROR")

    def test_approver_denied(self, db, ctx):
        err(calc(db, ctx(SALES_APPROVER), employee_id="EMP-001", pay_period="2026-11"), "PERMISSION_DENIED")
