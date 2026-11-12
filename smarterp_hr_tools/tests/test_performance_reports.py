import pytest

from conftest import EMPLOYEE, EMPLOYEE_2, HR_MANAGER, SALES_APPROVER
from helpers import err, fields_in_error, ok
from smarterp_hr import TOOLS

perf, capacity, report = (TOOLS["calculate_performance_metrics"], TOOLS["analyze_workforce_capacity"],
                          TOOLS["generate_hr_report"])


class TestPerformanceMetrics:
    def test_score_formula_and_rating(self, db, ctx):
        row = db.one("SELECT * FROM performance_metrics WHERE employee_id='EMP-001'")
        d = ok(perf(db, ctx(EMPLOYEE), employee_id=EMPLOYEE))
        expected = 0.4 * row["quality_score"] + 30 * row["on_time_rate"] + 30 * min(row["tasks_completed"] / 40, 1)
        assert d["composite_score"] == pytest.approx(expected, abs=0.01)
        assert d["computed_rating"] in "ABCD" and d["utilized_hours"] == round(row["capacity_hours"] * row["utilization_rate"], 1)

    def test_mismatch_with_stored_rating_is_flagged(self, db, ctx):
        db.execute("UPDATE performance_metrics SET performance_rating='D', quality_score=95, on_time_rate=0.99, "
                   "tasks_completed=40 WHERE employee_id='EMP-001'")
        r = perf(db, ctx(EMPLOYEE), employee_id=EMPLOYEE)
        d = ok(r)
        assert d["computed_rating"] == "A" and d["ratings_match"] is False and r["warnings"]

    def test_matching_rating_has_no_warning(self, db, ctx):
        db.execute("UPDATE performance_metrics SET performance_rating='A', quality_score=95, on_time_rate=0.99, "
                   "tasks_completed=40 WHERE employee_id='EMP-001'")
        r = perf(db, ctx(EMPLOYEE), employee_id=EMPLOYEE)
        assert ok(r)["ratings_match"] is True and r["warnings"] == []

    def test_tasks_above_target_are_capped(self, db, ctx):
        db.execute("UPDATE performance_metrics SET tasks_completed=400 WHERE employee_id='EMP-001'")
        a = ok(perf(db, ctx(EMPLOYEE), employee_id=EMPLOYEE))["composite_score"]
        db.execute("UPDATE performance_metrics SET tasks_completed=40 WHERE employee_id='EMP-001'")
        assert ok(perf(db, ctx(EMPLOYEE), employee_id=EMPLOYEE))["composite_score"] == a

    def test_rbac(self, db, ctx):
        err(perf(db, ctx(EMPLOYEE), employee_id=EMPLOYEE_2), "PERMISSION_DENIED")
        ok(perf(db, ctx(HR_MANAGER), employee_id=EMPLOYEE_2))
        ok(perf(db, ctx(SALES_APPROVER), employee_id=EMPLOYEE_2))

    def test_no_data_returns_insufficient_evidence(self, db, ctx):
        err(perf(db, ctx(HR_MANAGER), employee_id=EMPLOYEE, period="2020-Q1"), "NO_DATA",
            status="insufficient_evidence")

    @pytest.mark.parametrize("bad", ["2026-Q5", "2026Q3", "Q3", "2026-03"])
    def test_bad_period(self, db, ctx, bad):
        assert "period" in fields_in_error(err(perf(db, ctx(HR_MANAGER), employee_id=EMPLOYEE, period=bad),
                                               "VALIDATION_ERROR"))

    def test_unknown_employee(self, db, ctx):
        err(perf(db, ctx(HR_MANAGER), employee_id="EMP-999"), "NOT_FOUND")


class TestWorkforceCapacity:
    def test_company_capacity_matches_raw_data(self, db, ctx):
        d = ok(capacity(db, ctx(HR_MANAGER)))
        raw = db.one("SELECT SUM(capacity_hours) c, SUM(capacity_hours*utilization_rate) u, COUNT(*) n FROM performance_metrics")
        assert d["headcount"] == raw["n"] == 25
        assert d["total_capacity_hours"] == round(raw["c"], 1) and d["utilized_hours"] == round(raw["u"], 1)
        assert d["available_hours"] == pytest.approx(d["total_capacity_hours"] - d["utilized_hours"], abs=0.11)

    def test_overloaded_and_underutilized_flags(self, db, ctx):
        d = ok(capacity(db, ctx(HR_MANAGER)))
        raw = db.query("SELECT employee_id, utilization_rate u FROM performance_metrics")
        assert set(d["overloaded_employees"]) == {r["employee_id"] for r in raw if r["u"] >= 0.95}
        assert set(d["underutilized_employees"]) == {r["employee_id"] for r in raw if r["u"] < 0.70}
        assert d["overloaded_employees"] and d["underutilized_employees"]

    def test_department_filter(self, db, ctx):
        d = ok(capacity(db, ctx(HR_MANAGER), department_id="DPT-05"))
        assert 0 < d["headcount"] < 25 and d["department_id"] == "DPT-05"

    def test_inactive_employees_are_excluded(self, db, ctx):
        db.execute("UPDATE employees SET active = 0 WHERE employee_id = 'EMP-001'")
        assert ok(capacity(db, ctx(HR_MANAGER)))["headcount"] == 24

    def test_no_data(self, db, ctx):
        err(capacity(db, ctx(HR_MANAGER), period="2020-Q1"), "NO_DATA", status="insufficient_evidence")

    def test_rbac_and_unknown_department(self, db, ctx):
        err(capacity(db, ctx(EMPLOYEE)), "PERMISSION_DENIED")
        ok(capacity(db, ctx(SALES_APPROVER)))
        err(capacity(db, ctx(HR_MANAGER), department_id="DPT-99"), "NOT_FOUND")


class TestGenerateHRReport:
    @pytest.mark.parametrize("rt,section", [("headcount", "headcount"), ("attendance", "attendance"),
                                            ("leave", "leave"), ("payroll", "payroll"),
                                            ("performance", "performance")])
    def test_each_single_report(self, db, ctx, rt, section):
        d = ok(report(db, ctx(HR_MANAGER), report_type=rt, start_date="2026-08-03", end_date="2026-10-30"))
        assert list(d["sections"]) == [section] and d["report_type"] == rt

    def test_executive_summary_has_all_sections(self, db, ctx):
        d = ok(report(db, ctx(HR_MANAGER), report_type="executive_summary",
                      start_date="2026-08-03", end_date="2026-10-30"))
        assert set(d["sections"]) == {"headcount", "attendance", "leave", "payroll", "performance", "capacity"}

    def test_headcount_numbers(self, db, ctx):
        s = ok(report(db, ctx(HR_MANAGER), report_type="headcount"))["sections"]["headcount"]
        assert s["active_headcount"] == 25 and s["inactive_employees"] == 0
        assert sum(x["headcount"] for x in s["departments"]) == 25

    def test_payroll_section_equals_payroll_tool(self, db, ctx):
        rep = ok(report(db, ctx(HR_MANAGER), report_type="payroll"))["sections"]["payroll"]
        assert rep == ok(TOOLS["get_payroll_summary"](db, ctx(HR_MANAGER)))["summary"]

    def test_attendance_section_equals_attendance_tool(self, db, ctx):
        kw = dict(start_date="2026-08-03", end_date="2026-10-30")
        rep = ok(report(db, ctx(HR_MANAGER), report_type="attendance", **kw))["sections"]["attendance"]
        tool = ok(TOOLS["calculate_attendance_summary"](db, ctx(HR_MANAGER), **kw))
        assert rep["totals"]["present"] == tool["totals"]["present"]

    def test_department_filter_is_applied(self, db, ctx):
        s = ok(report(db, ctx(HR_MANAGER), report_type="headcount", department_id="DPT-05"))["sections"]["headcount"]
        assert [x["department_id"] for x in s["departments"]] == ["DPT-05"]

    def test_leave_section_counts_requests(self, db, ctx):
        s = ok(report(db, ctx(HR_MANAGER), report_type="leave", start_date="2026-01-01",
                      end_date="2026-12-31"))["sections"]["leave"]
        assert sum(v["requests"] for v in s["by_status"].values()) == db.one("SELECT COUNT(*) n FROM leave_requests")["n"]

    def test_empty_payroll_period_warns(self, db, ctx):
        r = report(db, ctx(HR_MANAGER), report_type="payroll", pay_period="2020-01")
        assert ok(r)["sections"]["payroll"]["employee_count"] == 0 and r["warnings"]

    def test_rbac_and_validation(self, db, ctx):
        err(report(db, ctx(SALES_APPROVER), report_type="headcount"), "PERMISSION_DENIED")
        err(report(db, ctx(HR_MANAGER), report_type="secret_salaries"), "VALIDATION_ERROR")
        err(report(db, ctx(HR_MANAGER), report_type="attendance", start_date="2026-08-03"), "VALIDATION_ERROR")
        err(report(db, ctx(HR_MANAGER), report_type="attendance", start_date="2026-10-30", end_date="2026-08-03"),
            "VALIDATION_ERROR")
        err(report(db, ctx(HR_MANAGER), report_type="headcount", department_id="DPT-99"), "NOT_FOUND")
