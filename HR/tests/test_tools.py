from app.schemas import ErrorCode


def code(result):
    return result.error.code if result.error else None


# ----------------------------- auth ---------------------------------------- #
def test_login_requires_matching_email(env):
    from app.auth import authenticate
    assert authenticate(env.store, "EMP-001", "employee001@company.com").role == "employee"
    assert authenticate(env.store, "EMP-001", "wrong@company.com") is None
    assert authenticate(env.store, "EMP-999", "x@x.com") is None


# ----------------------------- get_employee -------------------------------- #
def test_employee_reads_own_record_by_default(env):
    r = env.run("get_employee", "EMP-001")
    assert r.ok and r.data["employee"]["employee_id"] == "EMP-001"
    assert r.data["employee"]["department_name"] == "Sales"


def test_employee_cannot_read_someone_else(env):
    r = env.run("get_employee", "EMP-001", employee_id="EMP-002")
    assert code(r) == ErrorCode.PERMISSION_DENIED


def test_employee_cannot_list_department(env):
    assert code(env.run("get_employee", "EMP-001", department_id="DPT-01")) == ErrorCode.PERMISSION_DENIED


def test_manager_sees_own_department_only(env):
    assert env.run("get_employee", "EMP-010", employee_id="EMP-004").ok          # Finance, same dept
    assert code(env.run("get_employee", "EMP-010", employee_id="EMP-001")) == ErrorCode.PERMISSION_DENIED
    assert env.run("get_employee", "EMP-010", department_id="DPT-04").data["count"] >= 1


def test_hr_manager_sees_everyone(env):
    assert env.run("get_employee", "EMP-005", employee_id="EMP-001").ok
    assert env.run("get_employee", "EMP-005", department_id="DPT-01").ok


def test_get_employee_validation_and_not_found(env):
    assert code(env.run("get_employee", "EMP-005", employee_id="bad-id")) == ErrorCode.VALIDATION_ERROR
    assert code(env.run("get_employee", "EMP-005", employee_id="EMP-999")) == ErrorCode.NOT_FOUND
    assert code(env.run("get_employee", "EMP-005", employee_id="EMP-001", department_id="DPT-01")) == ErrorCode.VALIDATION_ERROR
    assert code(env.run("get_employee", "EMP-005", employee_id="EMP-001", hack="x")) == ErrorCode.VALIDATION_ERROR


def test_lowercase_id_is_normalised(env):
    assert env.run("get_employee", "EMP-005", employee_id="emp-001").ok


# ----------------------------- payroll ------------------------------------- #
def test_payroll_own_and_private(env):
    r = env.run("get_payroll_summary", "EMP-001")
    assert r.ok and r.data["employee_id"] == "EMP-001" and r.data["net_pay"] == 12240.0
    assert code(env.run("get_payroll_summary", "EMP-001", employee_id="EMP-002")) == ErrorCode.PERMISSION_DENIED
    assert code(env.run("get_payroll_summary", "EMP-010", employee_id="EMP-004")) == ErrorCode.PERMISSION_DENIED  # even own-dept manager
    assert env.run("get_payroll_summary", "EMP-005", employee_id="EMP-004").ok                                   # HR can


def test_payroll_department_totals(env):
    assert env.run("get_payroll_summary", "EMP-010", department_id="DPT-04").data["scope"] == "department"
    assert code(env.run("get_payroll_summary", "EMP-010", department_id="DPT-01")) == ErrorCode.PERMISSION_DENIED
    assert code(env.run("get_payroll_summary", "EMP-001", department_id="DPT-01")) == ErrorCode.PERMISSION_DENIED
    assert code(env.run("get_payroll_summary", "EMP-001", period="2020-01")) == ErrorCode.NOT_FOUND
    assert code(env.run("get_payroll_summary", "EMP-001", period="2020-13")) == ErrorCode.VALIDATION_ERROR


# ----------------------------- suppliers / POs ----------------------------- #
def test_supplier_lookup_and_role(env):
    r = env.run("get_supplier", "EMP-020", supplier_id="SUP-001")
    assert r.ok and r.data["suppliers"][0]["supplier_name"] == "Supplier 001"
    assert env.run("get_supplier", "EMP-020", name="supplier 00").data["count"] >= 2
    assert code(env.run("get_supplier", "EMP-001", supplier_id="SUP-001")) == ErrorCode.PERMISSION_DENIED
    assert code(env.run("get_supplier", "EMP-020", supplier_id="SUP-999")) == ErrorCode.NOT_FOUND
    assert code(env.run("get_supplier", "EMP-020")) == ErrorCode.VALIDATION_ERROR


def test_po_status(env):
    r = env.run("get_purchase_order_status", "EMP-020", po_id="PO-002")
    po = r.data["purchase_orders"][0]
    assert po["status"] == "draft" and po["total_amount"] == round(100 * 372.19 + 50 * 78.91, 2) and len(po["lines"]) == 2
    assert env.run("get_purchase_order_status", "EMP-014", status="pending_approval").data["count"] == 6
    assert code(env.run("get_purchase_order_status", "EMP-001", po_id="PO-002")) == ErrorCode.PERMISSION_DENIED
    assert code(env.run("get_purchase_order_status", "EMP-020", po_id="PO-999")) == ErrorCode.NOT_FOUND


# ----------------------------- update_employee ----------------------------- #
def test_update_employee_persists_and_verifies(env):
    r = env.run("update_employee", "EMP-005", employee_id="EMP-001", full_name="Ahmed Ali", email="ahmed@company.com")
    assert r.ok and r.verified is True
    row = env.store.find("employees", "employee_id", "EMP-001")
    assert row["full_name"] == "Ahmed Ali" and row["email"] == "ahmed@company.com"


def test_update_employee_dry_run_does_not_write(env):
    r = env.registry.execute("update_employee", {"employee_id": "EMP-001", "active": False},
                             env.login("EMP-005"), "c", dry_run=True)
    assert r.ok and r.dry_run
    assert env.store.find("employees", "employee_id", "EMP-001")["active"] == "True"


def test_update_employee_rules(env):
    assert code(env.run("update_employee", "EMP-001", employee_id="EMP-001", role="manager")) == ErrorCode.PERMISSION_DENIED
    assert code(env.run("update_employee", "EMP-010", employee_id="EMP-004", full_name="X Y")) == ErrorCode.PERMISSION_DENIED  # non-HR manager
    assert code(env.run("update_employee", "EMP-005", employee_id="EMP-005", role="employee")) == ErrorCode.PERMISSION_DENIED  # self-demotion
    assert code(env.run("update_employee", "EMP-005", employee_id="EMP-001", email="employee002@company.com")) == ErrorCode.CONFLICT
    assert code(env.run("update_employee", "EMP-005", employee_id="EMP-001")) == ErrorCode.VALIDATION_ERROR
    assert code(env.run("update_employee", "EMP-005", employee_id="EMP-001", email="not-an-email")) == ErrorCode.VALIDATION_ERROR
    assert code(env.run("update_employee", "EMP-005", employee_id="EMP-001", role="admin")) == ErrorCode.VALIDATION_ERROR
    assert code(env.run("update_employee", "EMP-005", employee_id="EMP-999", role="manager")) == ErrorCode.NOT_FOUND
    assert code(env.run("update_employee", "EMP-005", employee_id="EMP-001", role="employee")) == ErrorCode.CONFLICT  # no change


# ----------------------------- assign_department --------------------------- #
def test_assign_department(env):
    r = env.run("assign_department", "EMP-005", employee_id="EMP-001", department_id="DPT-03")
    assert r.ok and r.verified
    assert env.store.find("employees", "employee_id", "EMP-001")["department_id"] == "DPT-03"
    assert code(env.run("assign_department", "EMP-005", employee_id="EMP-001", department_id="DPT-03")) == ErrorCode.CONFLICT
    assert code(env.run("assign_department", "EMP-005", employee_id="EMP-001", department_id="DPT-99")) == ErrorCode.NOT_FOUND
    assert code(env.run("assign_department", "EMP-001", employee_id="EMP-001", department_id="DPT-02")) == ErrorCode.PERMISSION_DENIED


# ----------------------------- update_order_status ------------------------- #
def test_approve_po_updates_both_files(env):
    r = env.run("update_order_status", "EMP-007", po_id="PO-006", new_status="approved")   # requested by EMP-023
    assert r.ok and r.verified
    po = env.store.find("purchase_orders", "po_id", "PO-006")
    assert po["status"] == "approved" and po["approved_by"] == "EMP-007"
    assert env.store.find("approval_requests", "related_id", "PO-006")["status"] == "approved"


def test_cannot_approve_own_request(env):
    # PO-001 was requested by EMP-007 (an approver) -> segregation of duties
    assert code(env.run("update_order_status", "EMP-007", po_id="PO-001", new_status="approved")) == ErrorCode.PERMISSION_DENIED


def test_po_transition_rules(env):
    assert code(env.run("update_order_status", "EMP-007", po_id="PO-003", new_status="draft")) == ErrorCode.INVALID_STATE   # received is final
    assert code(env.run("update_order_status", "EMP-007", po_id="PO-002", new_status="approved")) == ErrorCode.INVALID_STATE  # draft -> approved skips a step
    assert code(env.run("update_order_status", "EMP-007", po_id="PO-006", new_status="rejected")) == ErrorCode.VALIDATION_ERROR  # reason missing
    assert env.run("update_order_status", "EMP-007", po_id="PO-006", new_status="rejected", reason="Over budget").ok
    assert code(env.run("update_order_status", "EMP-007", po_id="PO-006", new_status="rejected", reason="x")) == ErrorCode.CONFLICT
    assert code(env.run("update_order_status", "EMP-001", po_id="PO-006", new_status="approved")) == ErrorCode.PERMISSION_DENIED
    assert code(env.run("update_order_status", "EMP-007", po_id="PO-999", new_status="approved")) == ErrorCode.NOT_FOUND


def test_draft_to_pending_needs_procurement_or_approver(env):
    assert code(env.run("update_order_status", "EMP-010", po_id="PO-002", new_status="pending_approval")) == ErrorCode.PERMISSION_DENIED  # Finance manager
    assert env.run("update_order_status", "EMP-020", po_id="PO-002", new_status="pending_approval").ok                                    # Procurement manager


# ----------------------------- reports ------------------------------------- #
def test_hr_reports(env):
    for rt in ("headcount", "attendance", "leave", "payroll", "performance"):
        r = env.run("generate_hr_report", "EMP-005", report_type=rt)
        assert r.ok and r.data["rows"], rt
    assert len(list(env.reports.glob("hr_*.json"))) == 5


def test_report_scope_for_other_managers(env):
    own = env.run("generate_hr_report", "EMP-010", report_type="headcount")
    assert own.ok and len(own.data["rows"]) == 1 and own.data["scope"] == "Finance"
    assert code(env.run("generate_hr_report", "EMP-010", report_type="headcount", department_id="DPT-01")) == ErrorCode.PERMISSION_DENIED
    assert code(env.run("generate_hr_report", "EMP-010", report_type="payroll")) == ErrorCode.PERMISSION_DENIED
    assert code(env.run("generate_hr_report", "EMP-001", report_type="headcount")) == ErrorCode.PERMISSION_DENIED
    assert code(env.run("generate_hr_report", "EMP-005", report_type="salary")) == ErrorCode.VALIDATION_ERROR


# ----------------------------- audit + registry ---------------------------- #
def test_every_call_is_audited(env):
    before = len(env.store.read("audit_events"))
    env.run("get_employee", "EMP-001")                                   # success
    env.run("get_employee", "EMP-001", employee_id="EMP-002")            # denied
    env.run("get_employee", "EMP-001", employee_id="bad")                # error
    rows = env.store.read("audit_events")[before:]
    assert [r["outcome"] for r in rows] == ["success", "denied", "error"]
    assert all(r["actor"] == "EMP-001" and r["correlation_id"] == "test-corr" for r in rows)


def test_unknown_tool_and_llm_tool_visibility(env):
    assert code(env.run("delete_everything", "EMP-005")) == ErrorCode.UNKNOWN_TOOL
    names = lambda emp: {t["function"]["name"] for t in env.registry.llm_tools(env.login(emp))}
    assert names("EMP-001") == {"get_employee", "get_payroll_summary"}
    assert "update_employee" not in names("EMP-010") and "generate_hr_report" in names("EMP-010")
    assert len(names("EMP-005")) == 8
    assert "update_order_status" in names("EMP-007") and "update_employee" not in names("EMP-007")


def test_repeated_hr_reports_do_not_overwrite_each_other(env):
    first = env.run("generate_hr_report", "EMP-005", report_type="headcount")
    second = env.run("generate_hr_report", "EMP-005", report_type="headcount")
    assert first.ok and second.ok
    assert first.data["report_file"] != second.data["report_file"]
    assert len(list(env.reports.glob("hr_headcount_all_*.json"))) == 2
