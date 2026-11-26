import pytest

from conftest import EMPLOYEE, EMPLOYEE_2, HR_MANAGER
from helpers import err, fields_in_error, ok
from smarterp_hr import TOOLS

summary, submit = TOOLS["calculate_attendance_summary"], TOOLS["submit_leave_request"]
FULL = dict(start_date="2026-08-03", end_date="2026-10-30")     # the dataset's whole range (65 weekdays)


class TestAttendanceSummary:
    def test_full_period_for_one_employee_matches_raw_data(self, db, ctx):
        s = ok(summary(db, ctx(EMPLOYEE), **FULL))["summary"]
        raw = {r["status"]: r["c"] for r in db.query(
            "SELECT status, COUNT(*) c FROM attendance WHERE employee_id='EMP-001' GROUP BY status")}
        hours = db.one("SELECT SUM(hours_worked) h FROM attendance WHERE employee_id='EMP-001'")["h"]
        assert s["working_days"] == 65 and s["records"] == sum(raw.values()) and s["missing_records"] == 0
        for k in ("present", "late", "absent", "leave"):
            assert s[k] == raw.get(k, 0)
        assert s["hours_worked"] == round(hours, 2)

    def test_rates_are_consistent(self, db, ctx):
        s = ok(summary(db, ctx(HR_MANAGER), employee_id="EMP-004", **FULL))["summary"]
        worked = s["present"] + s["late"]
        assert s["attendance_rate"] == pytest.approx(worked / (worked + s["absent"]), abs=1e-4)
        assert s["punctuality_rate"] == pytest.approx(s["present"] / worked, abs=1e-4)

    def test_weekdays_only_counting(self, db, ctx):
        s = ok(summary(db, ctx(EMPLOYEE), start_date="2026-08-01", end_date="2026-08-09"))["summary"]
        assert s["working_days"] == 5                  # Sat 1st ... Sun 9th -> Mon-Fri only

    def test_manager_company_and_department_views(self, db, ctx):
        d = ok(summary(db, ctx(HR_MANAGER), **FULL))
        assert d["scope"] == "company" and d["employee_count"] == 25 and len(d["employees"]) == 25
        assert d["totals"]["present"] == sum(e["present"] for e in d["employees"])
        dep = ok(summary(db, ctx(HR_MANAGER), department_id="DPT-05", **FULL))
        assert dep["scope"] == "department" and 0 < dep["employee_count"] < 25

    def test_employee_cannot_see_others_or_company(self, db, ctx):
        err(summary(db, ctx(EMPLOYEE), employee_id=EMPLOYEE_2, **FULL), "PERMISSION_DENIED")
        err(summary(db, ctx(EMPLOYEE), department_id="DPT-01", **FULL), "PERMISSION_DENIED")

    def test_period_without_records_warns(self, db, ctx):
        r = summary(db, ctx(EMPLOYEE), start_date="2025-01-01", end_date="2025-01-31")
        s = ok(r)["summary"]
        assert s["records"] == 0 and s["attendance_rate"] is None and r["warnings"]

    def test_partial_records_warn_about_missing_days(self, db, ctx):
        db.execute("DELETE FROM attendance WHERE employee_id='EMP-001' AND attendance_date='2026-08-05'")
        r = summary(db, ctx(EMPLOYEE), **FULL)
        assert ok(r)["summary"]["missing_records"] == 1 and r["warnings"]

    @pytest.mark.parametrize("kw", [
        dict(start_date="2026-10-30", end_date="2026-08-03"),      # reversed
        dict(start_date="2024-01-01", end_date="2026-01-01"),      # > 366 days
        dict(start_date="03/08/2026", end_date="2026-10-30"),      # wrong format
        dict(start_date="2026-02-30", end_date="2026-03-01"),      # impossible date
        dict(start_date="2026-08-03")])                            # missing end
    def test_invalid_dates(self, db, ctx, kw):
        err(summary(db, ctx(EMPLOYEE), **kw), "VALIDATION_ERROR")

    def test_unknown_employee_and_department(self, db, ctx):
        err(summary(db, ctx(HR_MANAGER), employee_id="EMP-999", **FULL), "NOT_FOUND")
        err(summary(db, ctx(HR_MANAGER), department_id="DPT-99", **FULL), "NOT_FOUND")


class TestSubmitLeaveRequest:
    BASE = dict(employee_id=EMPLOYEE, leave_type="annual", start_date="2026-12-01", end_date="2026-12-05")

    def test_success_calendar_days_and_pending_status(self, db, ctx):
        d = ok(submit(db, ctx(EMPLOYEE), **self.BASE))
        assert d["days"] == 5 and d["status"] == "pending" and d["leave_request_id"].startswith("LV-001-")
        row = db.one("SELECT * FROM leave_requests WHERE leave_request_id = ?", (d["leave_request_id"],))
        assert row["status"] == "pending" and row["days"] == 5
        assert d["available_if_approved"] == d["available_before_request"] - 5

    def test_id_is_unique_per_submission(self, db, ctx):
        a = ok(submit(db, ctx(EMPLOYEE), **self.BASE))["leave_request_id"]
        b = ok(submit(db, ctx(EMPLOYEE), **{**self.BASE, "start_date": "2026-12-10", "end_date": "2026-12-11"}))["leave_request_id"]
        assert a != b

    def test_approver_is_an_active_manager_other_than_requester(self, db, ctx):
        d = ok(submit(db, ctx(EMPLOYEE), **self.BASE))
        ap = db.one("SELECT role, active FROM employees WHERE employee_id = ?", (d["approver_id"],))
        assert ap["role"] == "manager" and ap["active"] == 1 and d["approver_id"] != EMPLOYEE

    def test_manager_requesting_leave_gets_a_different_approver(self, db, ctx):
        d = ok(submit(db, ctx(HR_MANAGER), **{**self.BASE, "employee_id": HR_MANAGER}))
        assert d["approver_id"] != HR_MANAGER

    def test_pending_requests_reduce_available_balance(self, db, ctx):
        first = ok(submit(db, ctx(EMPLOYEE), **self.BASE))
        second = ok(submit(db, ctx(EMPLOYEE), **{**self.BASE, "start_date": "2026-12-10", "end_date": "2026-12-11"}))
        assert second["available_before_request"] == first["available_if_approved"]

    def test_insufficient_balance(self, db, ctx):
        r = err(submit(db, ctx(EMPLOYEE), **{**self.BASE, "start_date": "2026-12-01", "end_date": "2027-01-29"}),
                "INSUFFICIENT_BALANCE")
        assert r["details"]["requested_days"] == 60
        assert db.one("SELECT COUNT(*) n FROM leave_requests WHERE start_date='2026-12-01'")["n"] == 0

    def test_unpaid_leave_has_no_balance_limit(self, db, ctx):
        assert ok(submit(db, ctx(EMPLOYEE), **{**self.BASE, "leave_type": "unpaid",
                         "end_date": "2026-12-30"}))["available_before_request"] is None

    def test_overlap_with_existing_request(self, db, ctx):      # LV-001-01 pending 2026-09-16..19
        r = err(submit(db, ctx(EMPLOYEE), employee_id=EMPLOYEE, leave_type="sick",
                       start_date="2026-09-17", end_date="2026-09-18"), "LEAVE_OVERLAP")
        assert r["details"]["conflicting_request"]

    def test_back_to_back_is_not_overlap(self, db, ctx):
        ok(submit(db, ctx(EMPLOYEE), **self.BASE))
        ok(submit(db, ctx(EMPLOYEE), **{**self.BASE, "start_date": "2026-12-06", "end_date": "2026-12-06"}))

    def test_annual_cannot_start_in_the_past_but_sick_can(self, db, ctx):
        err(submit(db, ctx(EMPLOYEE), **{**self.BASE, "start_date": "2026-11-01", "end_date": "2026-11-02"}),
            "INVALID_DATES")
        ok(submit(db, ctx(EMPLOYEE), employee_id=EMPLOYEE, leave_type="sick",
                  start_date="2026-11-05", end_date="2026-11-06"))

    def test_employee_cannot_file_for_someone_else_but_manager_can(self, db, ctx):
        err(submit(db, ctx(EMPLOYEE), **{**self.BASE, "employee_id": EMPLOYEE_2}), "PERMISSION_DENIED")
        ok(submit(db, ctx(HR_MANAGER), **{**self.BASE, "employee_id": EMPLOYEE_2}))

    def test_inactive_and_unknown_employee(self, db, ctx):
        db.execute("UPDATE employees SET active = 0 WHERE employee_id = 'EMP-002'")
        err(submit(db, ctx(HR_MANAGER), **{**self.BASE, "employee_id": "EMP-002"}), "EMPLOYEE_INACTIVE")
        err(submit(db, ctx(HR_MANAGER), **{**self.BASE, "employee_id": "EMP-999"}), "NOT_FOUND")

    def test_no_approver_available(self, db, ctx):
        c = ctx(EMPLOYEE)
        db.execute("UPDATE employees SET active = 0 WHERE role = 'manager'")
        err(submit(db, c, **self.BASE), "NO_APPROVER")

    @pytest.mark.parametrize("kw", [
        {"end_date": "2026-11-30"},                         # end before start
        {"leave_type": "vacation"},                         # not an allowed type
        {"end_date": "2027-03-01"},                         # > 60 days
        {"start_date": "tomorrow"},                         # not a date
        {"reason": "x" * 301}])
    def test_invalid_inputs(self, db, ctx, kw):
        err(submit(db, ctx(EMPLOYEE), **{**self.BASE, **kw}), "VALIDATION_ERROR")

    def test_missing_fields_are_reported_by_name(self, db, ctx):
        r = err(submit(db, ctx(EMPLOYEE), employee_id=EMPLOYEE), "VALIDATION_ERROR")
        assert {"leave_type", "start_date", "end_date"} <= fields_in_error(r)

    def test_request_is_atomic_when_insert_fails(self, db, ctx):
        c = ctx(EMPLOYEE)
        db.conn.execute("CREATE TRIGGER no_insert BEFORE INSERT ON leave_requests "
                        "BEGIN SELECT RAISE(ABORT, 'boom'); END")
        err(submit(db, c, **self.BASE), "DB_ERROR")
