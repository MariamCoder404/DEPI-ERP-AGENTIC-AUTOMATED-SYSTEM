import pytest

from conftest import EMPLOYEE, HR_MANAGER, PROC_APPROVER, PROC_MANAGER, SALES_APPROVER
from helpers import err, fields_in_error, ok
from smarterp_hr import TOOLS

get_supplier = TOOLS["get_supplier"]
get_po = TOOLS["get_purchase_order_status"]
update_status = TOOLS["update_order_status"]


def status_of(db, po):
    return db.one("SELECT status FROM purchase_orders WHERE po_id = ?", (po,))["status"]


# ============================================================ get_supplier
class TestGetSupplier:
    def test_by_id(self, db, ctx):
        d = ok(get_supplier(db, ctx(EMPLOYEE), supplier_id="SUP-001"))
        assert d["supplier"]["supplier_id"] == "SUP-001" and d["supplier"]["active"] is True
        assert d["products_count"] > 0 and "products" not in d

    def test_by_name_case_insensitive_with_products(self, db, ctx):
        d = ok(get_supplier(db, ctx(EMPLOYEE), supplier_name="supplier 001", include_products=True))
        assert len(d["products"]) == d["products_count"]
        assert isinstance(d["products"][0]["available"], bool)

    def test_not_found(self, db, ctx):
        err(get_supplier(db, ctx(EMPLOYEE), supplier_id="SUP-999"), "NOT_FOUND")
        err(get_supplier(db, ctx(EMPLOYEE), supplier_name="Nobody Ltd"), "NOT_FOUND")

    @pytest.mark.parametrize("kw", [{}, {"supplier_id": "SUP-001", "supplier_name": "Supplier 001"}])
    def test_exactly_one_identifier(self, db, ctx, kw):
        err(get_supplier(db, ctx(EMPLOYEE), **kw), "VALIDATION_ERROR")

    @pytest.mark.parametrize("bad", ["SUP1", "sup", "SUP-1000", "1; DROP TABLE suppliers"])
    def test_bad_id(self, db, ctx, bad):
        err(get_supplier(db, ctx(EMPLOYEE), supplier_id=bad), "VALIDATION_ERROR")

    def test_include_products_must_be_bool(self, db, ctx):
        err(get_supplier(db, ctx(EMPLOYEE), supplier_id="SUP-001", include_products="maybe"), "VALIDATION_ERROR")

    def test_inactive_supplier_warns(self, db, ctx):
        db.execute("UPDATE suppliers SET active = 0 WHERE supplier_id = 'SUP-001'")
        r = get_supplier(db, ctx(EMPLOYEE), supplier_id="SUP-001")
        assert ok(r)["supplier"]["active"] is False and r["warnings"]


# ============================================================ get_purchase_order_status
class TestGetPOStatus:
    def test_pending_po(self, db, ctx):
        d = ok(get_po(db, ctx(EMPLOYEE), po_id="PO-001"))
        assert d["status"] == "pending_approval" and d["total_amount"] == 29574.0
        assert d["requires_manager_approval"] is False
        assert d["allowed_next_statuses"] == ["approved", "rejected"]
        assert d["approval_request"]["approval_request_id"] == "APR-001"
        assert d["fully_received"] is False and d["receipt_progress"] == 0.0

    def test_large_po_requires_manager(self, db, ctx):
        assert ok(get_po(db, ctx(EMPLOYEE), po_id="PO-006"))["requires_manager_approval"] is True

    def test_received_po_progress(self, db, ctx):
        d = ok(get_po(db, ctx(EMPLOYEE), po_id="PO-003"))
        assert d["status"] == "received" and d["fully_received"] is True and d["receipt_progress"] == 1.0
        assert all(l["received_quantity"] >= l["ordered_quantity"] for l in d["lines"])

    def test_partial_receipt(self, db, ctx):
        l = db.one("SELECT sku, quantity FROM purchase_order_lines WHERE po_id='PO-005'")
        db.execute("UPDATE goods_receipts SET received_quantity = ? WHERE po_id='PO-005'", (l["quantity"] // 2,))
        d = ok(get_po(db, ctx(EMPLOYEE), po_id="PO-005"))
        assert d["fully_received"] is False and 0 < d["receipt_progress"] < 1

    def test_line_totals_add_up(self, db, ctx):
        d = ok(get_po(db, ctx(EMPLOYEE), po_id="PO-003"))
        assert round(sum(l["line_total"] for l in d["lines"]), 2) == d["total_amount"] == 128233.0

    def test_data_quality_warning_received_without_receipts(self, db, ctx):
        db.execute("DELETE FROM goods_receipts WHERE po_id = 'PO-003'")
        assert get_po(db, ctx(EMPLOYEE), po_id="PO-003")["warnings"]

    def test_not_found(self, db, ctx):
        err(get_po(db, ctx(EMPLOYEE), po_id="PO-999"), "ORDER_NOT_FOUND")

    @pytest.mark.parametrize("bad", ["SO-006", "PO-1", "po", "", None, "PO-001; --"])
    def test_bad_id(self, db, ctx, bad):
        err(get_po(db, ctx(EMPLOYEE), po_id=bad), "VALIDATION_ERROR")


# ============================================================ update_order_status
class TestUpdateOrderStatus:
    # ---- input validation
    def test_order_type_must_match_id_prefix(self, db, ctx):
        err(update_status(db, ctx(HR_MANAGER), order_type="sales", order_id="PO-001",
                          new_status="processing"), "VALIDATION_ERROR")
        err(update_status(db, ctx(HR_MANAGER), order_type="purchase", order_id="SO-006",
                          new_status="approved"), "VALIDATION_ERROR")

    def test_bad_order_type(self, db, ctx):
        r = err(update_status(db, ctx(HR_MANAGER), order_type="refund", order_id="PO-001",
                              new_status="approved"), "VALIDATION_ERROR")
        assert "order_type" in fields_in_error(r)

    def test_unknown_status_value(self, db, ctx):
        r = err(update_status(db, ctx(HR_MANAGER), order_type="purchase", order_id="PO-001",
                              new_status="shipped"), "INVALID_STATUS")
        assert "approved" in r["details"]["valid_statuses"]

    def test_order_not_found(self, db, ctx):
        err(update_status(db, ctx(HR_MANAGER), order_type="purchase", order_id="PO-999",
                          new_status="approved"), "ORDER_NOT_FOUND")

    def test_status_is_case_insensitive(self, db, ctx):
        ok(update_status(db, ctx(PROC_APPROVER), order_type="purchase", order_id="PO-001",
                         new_status=" APPROVED "))

    # ---- purchase: approval flow
    def test_approver_approves_small_po(self, db, ctx):
        d = ok(update_status(db, ctx(PROC_APPROVER), order_type="purchase", order_id="PO-001",
                             new_status="approved"))
        assert (d["old_status"], d["new_status"], d["approved_by"]) == ("pending_approval", "approved", PROC_APPROVER)
        assert status_of(db, "PO-001") == "approved"
        assert db.one("SELECT status FROM approval_requests WHERE related_id='PO-001'")["status"] == "approved"
        a = db.one("SELECT * FROM audit_events WHERE tool='update_order_status' ORDER BY rowid DESC")
        assert a["action"] == "pending_approval->approved" and a["outcome"] == "success"

    def test_self_approval_is_forbidden(self, db, ctx):      # EMP-007 raised APR-001 for PO-001
        err(update_status(db, ctx(SALES_APPROVER), order_type="purchase", order_id="PO-001",
                          new_status="approved"), "SELF_APPROVAL_FORBIDDEN")
        assert status_of(db, "PO-001") == "pending_approval"

    def test_approver_cannot_approve_po_over_limit(self, db, ctx):
        r = err(update_status(db, ctx(PROC_APPROVER), order_type="purchase", order_id="PO-006",
                              new_status="approved"), "APPROVAL_REQUIRED", status="approval_required")
        assert r["details"]["required_role"] == "manager"
        assert status_of(db, "PO-006") == "pending_approval"

    def test_manager_approves_po_over_limit(self, db, ctx):
        ok(update_status(db, ctx(PROC_MANAGER), order_type="purchase", order_id="PO-006",
                         new_status="approved"))
        assert status_of(db, "PO-006") == "approved"

    def test_employee_cannot_approve(self, db, ctx):
        err(update_status(db, ctx(EMPLOYEE), order_type="purchase", order_id="PO-001",
                          new_status="approved"), "PERMISSION_DENIED")

    def test_reject_requires_reason(self, db, ctx):
        r = err(update_status(db, ctx(PROC_APPROVER), order_type="purchase", order_id="PO-001",
                              new_status="rejected"), "VALIDATION_ERROR")
        assert "reason" in fields_in_error(r)
        assert status_of(db, "PO-001") == "pending_approval"

    def test_reject_with_reason(self, db, ctx):
        d = ok(update_status(db, ctx(PROC_APPROVER), order_type="purchase", order_id="PO-001",
                             new_status="rejected", reason="over budget"))
        assert d["approved_by"] is None and d["reason"] == "over budget"
        assert db.one("SELECT status FROM approval_requests WHERE related_id='PO-001'")["status"] == "rejected"

    def test_employee_submits_draft_and_approval_request_is_created(self, db, ctx):
        n = db.one("SELECT COUNT(*) AS n FROM approval_requests")["n"]
        ok(update_status(db, ctx(EMPLOYEE), order_type="purchase", order_id="PO-002",
                         new_status="pending_approval"))
        apr = db.one("SELECT * FROM approval_requests WHERE related_id = 'PO-002'")
        assert apr["requested_by"] == EMPLOYEE and apr["status"] == "pending"
        assert db.one("SELECT COUNT(*) AS n FROM approval_requests")["n"] == n + 1

    # ---- purchase: state machine
    @pytest.mark.parametrize("po,new", [("PO-002", "approved"), ("PO-002", "received"),
                                        ("PO-001", "draft"), ("PO-003", "draft"),
                                        ("PO-004", "approved"), ("PO-003", "pending_approval")])
    def test_invalid_transitions(self, db, ctx, po, new):
        r = err(update_status(db, ctx(PROC_MANAGER), order_type="purchase", order_id=po,
                              new_status=new), "INVALID_TRANSITION")
        assert "allowed_next_statuses" in r["details"]

    def test_same_status_is_idempotent_noop(self, db, ctx):
        d = ok(update_status(db, ctx(PROC_MANAGER), order_type="purchase", order_id="PO-001",
                             new_status="pending_approval"))
        assert d["changed"] is False

    def test_received_requires_goods_receipt(self, db, ctx):      # PO-007 approved, no receipts
        err(update_status(db, ctx(EMPLOYEE), order_type="purchase", order_id="PO-007",
                          new_status="received"), "RECEIPT_REQUIRED")
        db.execute("INSERT INTO goods_receipts VALUES ('GR-007-1','PO-007','SKU-001',10,'2026-11-09','WH-01')")
        ok(update_status(db, ctx(EMPLOYEE), order_type="purchase", order_id="PO-007", new_status="received"))
        assert status_of(db, "PO-007") == "received"

    def test_expected_current_status_guards_against_stale_updates(self, db, ctx):
        r = err(update_status(db, ctx(PROC_APPROVER), order_type="purchase", order_id="PO-001",
                              new_status="approved", expected_current_status="draft"), "STATE_CONFLICT")
        assert r["details"]["current_status"] == "pending_approval"

    def test_failed_update_leaves_everything_unchanged(self, db, ctx):
        before = db.query("SELECT * FROM approval_requests")
        update_status(db, ctx(PROC_APPROVER), order_type="purchase", order_id="PO-006", new_status="approved")
        assert db.query("SELECT * FROM approval_requests") == before

    # ---- sales
    def _so(self, db, status):
        return db.one("SELECT sales_order_id FROM sales_orders WHERE status = ?", (status,))["sales_order_id"]

    def test_sales_forward_flow(self, db, ctx):
        so = self._so(db, "confirmed")
        for nxt in ("processing", "shipped", "delivered"):
            d = ok(update_status(db, ctx(EMPLOYEE), order_type="sales", order_id=so, new_status=nxt))
            assert d["new_status"] == nxt
        assert db.one("SELECT status FROM sales_orders WHERE sales_order_id=?", (so,))["status"] == "delivered"

    def test_sales_cannot_skip_or_go_back(self, db, ctx):
        err(update_status(db, ctx(EMPLOYEE), order_type="sales", order_id=self._so(db, "confirmed"),
                          new_status="shipped"), "INVALID_TRANSITION")
        err(update_status(db, ctx(EMPLOYEE), order_type="sales", order_id=self._so(db, "delivered"),
                          new_status="shipped"), "INVALID_TRANSITION")

    def test_sales_rejects_purchase_statuses(self, db, ctx):
        err(update_status(db, ctx(EMPLOYEE), order_type="sales", order_id=self._so(db, "confirmed"),
                          new_status="approved"), "INVALID_STATUS")
