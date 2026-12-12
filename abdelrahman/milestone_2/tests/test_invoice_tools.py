"""
Milestone 2 — Supplier Invoice Reconciliation Unit Tests
========================================================
Covers ``reconcile_supplier_invoice`` across real SmartERP dataset records
and structured extracted invoice overrides.

Run with:
    python3 -m pytest abdelrahman/milestone_2/tests/test_invoice_tools.py -v

Owner: Abdelrahman Rizk
"""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from abdelrahman.milestone_1.schemas.m1_schemas import AuthContext, ToolStandardResponse
from abdelrahman.milestone_1.utils.audit_logger import (
    clear_audit_records,
    get_audit_records,
)
from abdelrahman.milestone_1.utils.dataset_loader import load_dataset_records
import abdelrahman.milestone_2.tools.invoice_tools as invoice_tools
from abdelrahman.milestone_2.schemas.invoice_schemas import (
    InvoiceLineInput,
    InvoiceOverrideInput,
    ReconcileInvoiceInput,
)
from abdelrahman.milestone_2.tools.invoice_tools import reconcile_supplier_invoice


@pytest.fixture(autouse=True)
def _clean_audit_log():
    clear_audit_records()
    yield
    clear_audit_records()


class TestReconcileSupplierInvoice:
    """Tests for ``reconcile_supplier_invoice``."""

    def test_reconcile_clean_matched_invoice_inv_005(self):
        """INV-005 (matched, EGP, PO-005, GR-005-1, DOC-002 clean) passes 3-way match."""
        params = ReconcileInvoiceInput(
            invoice_id="INV-005",
            caller_roles=["Accounts Payable"],
        )
        result = reconcile_supplier_invoice(params)

        assert isinstance(result, ToolStandardResponse)
        assert result.status == "success"
        assert result.approval_required is False
        assert result.data["invoice_id"] == "INV-005"
        assert result.data["po_id"] == "PO-005"
        assert result.data["supplier_id"] == "SUP-007"
        assert result.data["supplier_name"] == "Supplier 007"
        assert result.data["invoice_amount"] == 9403.0
        assert result.data["po_total"] == 9403.0
        assert result.data["amount_variance"] == 0.0
        assert result.data["currency"] == "EGP"
        assert result.data["currency_mismatch"] is False
        assert result.data["missing_goods_receipts"] == []
        assert result.data["review_status"] == "pass"
        assert len(result.data["line_variances"]) == 1
        assert result.data["line_variances"][0]["quantity_variance"] == 0
        assert len(result.evidence) >= 3

    def test_matching_totals_do_not_hide_source_discrepancy_inv_009(self):
        """
        INV-009 has 0.00 amount variance against PO-009, yet invoices.csv marks
        status='discrepancy' and DOC-003 has needs_review=True -> must flag needs_review.
        """
        params = ReconcileInvoiceInput(
            invoice_id="INV-009",
            caller_roles=["Finance Manager"],
        )
        result = reconcile_supplier_invoice(params)

        assert result.status == "needs_review"
        assert result.approval_required is True
        assert result.data["amount_variance"] == 0.0
        assert result.data["review_status"] == "needs_review"
        assert any("discrepancy" in r for r in result.data["review_reasons"])
        assert any(e.document_id == "POL-007" for e in result.evidence)

    def test_invoice_not_found_returns_failed(self):
        """Unknown invoice ID returns failed with INVOICE_NOT_FOUND."""
        params = ReconcileInvoiceInput(
            invoice_id="INV-999",
            caller_roles=["Accounts Payable"],
        )
        result = reconcile_supplier_invoice(params)

        assert result.status == "failed"
        assert result.error_code == "INVOICE_NOT_FOUND"
        assert result.data["error_code"] == "INVOICE_NOT_FOUND"
        assert result.approval_required is False

    def test_amount_variance_against_real_po_003(self):
        """Invoice amount differing from PO-003 total (128,233.00 EGP) triggers needs_review."""
        params = ReconcileInvoiceInput(
            invoice_id="INV-NEW-003",
            caller_roles=["Accounts Payable"],
            invoice_data=InvoiceOverrideInput(
                po_id="PO-003",
                supplier_id="SUP-002",
                invoice_amount=130_000.00,
                currency="EGP",
                line_items=[
                    InvoiceLineInput(sku="SKU-001", quantity=200, unit_price=495.0),
                    InvoiceLineInput(sku="SKU-011", quantity=150, unit_price=206.67),
                ],
            ),
        )
        result = reconcile_supplier_invoice(params)

        assert result.status == "needs_review"
        assert result.approval_required is True
        assert result.error_code == "AMOUNT_VARIANCE"
        assert result.data["po_total"] == 128233.0
        assert result.data["amount_variance"] == 1767.0
        assert result.data["review_status"] == "needs_review"

    def test_missing_goods_receipt_detected_on_approved_po_007(self):
        """
        PO-007 is approved in purchase_orders.csv (SUP-001, SKU-026 x100 @ 236.43)
        and has zero rows in goods_receipts.csv -> must detect missing goods receipt.
        """
        params = ReconcileInvoiceInput(
            invoice_id="INV-NEW-007",
            caller_roles=["Accounts Payable"],
            invoice_data=InvoiceOverrideInput(
                po_id="PO-007",
                supplier_id="SUP-001",
                invoice_amount=23643.0,
                currency="EGP",
            ),
        )
        result = reconcile_supplier_invoice(params)

        assert result.status == "needs_review"
        assert result.approval_required is True
        assert result.error_code == "MISSING_GOODS_RECEIPT"
        assert result.data["amount_variance"] == 0.0
        assert "SKU-026" in result.data["missing_goods_receipts"]
        assert result.data["line_variances"][0]["receipt_found"] is False
        assert result.data["line_variances"][0]["quantity_variance"] == -100

    def test_currency_mismatch_flagged(self):
        """USD invoice against EGP PO/dataset flags currency_mismatch."""
        params = ReconcileInvoiceInput(
            invoice_id="INV-USD-005",
            caller_roles=["Accounts Payable"],
            invoice_data=InvoiceOverrideInput(
                po_id="PO-005",
                supplier_id="SUP-007",
                invoice_amount=9403.0,
                currency="USD",
            ),
        )
        result = reconcile_supplier_invoice(params)

        assert result.status == "needs_review"
        assert result.data["currency_mismatch"] is True
        assert result.error_code == "CURRENCY_MISMATCH"

    def test_supplier_mismatch_flagged(self):
        """Invoice claiming wrong supplier vs PO-005 (SUP-007) triggers SUPPLIER_MISMATCH."""
        params = ReconcileInvoiceInput(
            invoice_id="INV-SUP-005",
            caller_roles=["Accounts Payable"],
            invoice_data=InvoiceOverrideInput(
                po_id="PO-005",
                supplier_id="SUP-001",
                invoice_amount=9403.0,
                currency="EGP",
            ),
        )
        result = reconcile_supplier_invoice(params)

        assert result.status == "needs_review"
        assert result.data["supplier_mismatch"] is True
        assert result.error_code == "SUPPLIER_MISMATCH"

    def test_missing_po_flagged(self):
        """Invoice referencing non-existent PO returns needs_review with PO_NOT_FOUND."""
        params = ReconcileInvoiceInput(
            invoice_id="INV-NOPO-1",
            caller_roles=["Accounts Payable"],
            invoice_data=InvoiceOverrideInput(
                po_id="PO-999",
                supplier_id="SUP-001",
                invoice_amount=1000.0,
                currency="EGP",
            ),
        )
        result = reconcile_supplier_invoice(params)

        assert result.status == "needs_review"
        assert result.approval_required is True
        assert result.error_code == "PO_NOT_FOUND"
        assert "purchase_order:PO-999" in result.data["missing_records"]

    def test_unapproved_rejected_po_flagged(self):
        """Invoice against rejected PO-004 is flagged for review."""
        params = ReconcileInvoiceInput(
            invoice_id="INV-REJ-004",
            caller_roles=["Accounts Payable"],
            invoice_data=InvoiceOverrideInput(
                po_id="PO-004",
                supplier_id="SUP-008",
                invoice_amount=35143.5,
                currency="EGP",
            ),
        )
        result = reconcile_supplier_invoice(params)

        assert result.status == "needs_review"
        assert result.data["po_status"] == "rejected"
        assert any("rejected" in r for r in result.data["review_reasons"])

    def test_unverified_auth_context_blocked(self):
        """Explicitly unverified AuthContext is blocked."""
        params = ReconcileInvoiceInput(
            invoice_id="INV-005",
            caller_roles=["Admin"],
            auth_context=AuthContext(actor_id="EMP-001", roles=["Admin"], verified=False),
        )
        result = reconcile_supplier_invoice(params)
        assert result.status == "blocked"
        assert result.error_code == "UNVERIFIED_AUTH_CONTEXT"

    def test_blank_invoice_id_rejected_by_schema(self):
        """Whitespace-only invoice_id fails Pydantic validation."""
        with pytest.raises(ValidationError):
            ReconcileInvoiceInput(invoice_id="   ", caller_roles=["Admin"])

    def test_audit_logging_and_correlation_id_propagation(self):
        """Audit entry captures correlation_id and reconciliation outcome."""
        cid = str(uuid.uuid4())
        params = ReconcileInvoiceInput(
            invoice_id="INV-005",
            caller_roles=["Accounts Payable"],
            auth_context=AuthContext(
                actor_id="EMP-010",
                roles=["Accounts Payable"],
                verified=True,
                auth_source="jwt",
            ),
            correlation_id=cid,
        )
        result = reconcile_supplier_invoice(params)
        assert result.correlation_id == cid

        records = get_audit_records(correlation_id=cid)
        assert len(records) == 1
        rec = records[0]
        assert rec.tool_name == "reconcile_supplier_invoice"
        assert rec.status == "success"
        assert rec.actor_id == "EMP-010"
        assert rec.auth_verified is True
        assert rec.inputs_hash
        assert rec.outputs_hash


class TestPhase2InvoiceHardeningAndThreeWayMatching:
    """Phase 1.1 M2 auth hardening and Phase 2 three-way/payment/duplicate/confidence tests."""

    def test_already_paid_invoice_blocked_inv_003_and_inv_021(self):
        """Paid invoices (INV-003 completed PAY-001, INV-021 status=paid) are blocked from re-payment."""
        res_003 = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-003", caller_roles=["Accounts Payable"])
        )
        assert res_003.status == "blocked"
        assert res_003.error_code == "ALREADY_PAID"
        assert res_003.data["payment_status"] == "completed"
        assert res_003.data["paid_amount"] == 128233.0

        res_021 = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-021", caller_roles=["Accounts Payable"])
        )
        assert res_021.status == "blocked"
        assert res_021.error_code == "ALREADY_PAID"
        assert res_021.data["payment_status"] == "pending"

    def test_restricted_amount_tolerance_and_verified_rbac_enforced(self, monkeypatch):
        """Non-zero amount_tolerance requires verified Finance Manager; dev env never bypasses."""
        monkeypatch.setenv("SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES", "true")
        unauth_tol = reconcile_supplier_invoice(
            ReconcileInvoiceInput(
                invoice_id="INV-005",
                caller_roles=["Finance Manager"],
                amount_tolerance=1.0,
            )
        )
        assert unauth_tol.status == "blocked"
        assert unauth_tol.error_code == "MISSING_AUTH_CONTEXT"

        sales_tol = reconcile_supplier_invoice(
            ReconcileInvoiceInput(
                invoice_id="INV-005",
                caller_roles=["Sales Manager"],
                auth_context=AuthContext(actor_id="EMP-025", roles=["Sales Manager"], verified=True),
                amount_tolerance=1.0,
            )
        )
        assert sales_tol.status == "blocked"
        assert sales_tol.error_code == "FORBIDDEN"

        verified_emp = reconcile_supplier_invoice(
            ReconcileInvoiceInput(
                invoice_id="INV-005",
                caller_roles=["employee"],
                auth_context=AuthContext(actor_id="EMP-001", roles=["employee"], verified=True),
            )
        )
        assert verified_emp.status == "blocked"
        assert verified_emp.error_code == "FORBIDDEN"

        fin_tol = reconcile_supplier_invoice(
            ReconcileInvoiceInput(
                invoice_id="INV-NEW-005-TOL",
                caller_roles=["Finance Manager"],
                auth_context=AuthContext(actor_id="EMP-010", roles=["Finance Manager"], verified=True),
                amount_tolerance=1.0,
                invoice_data=InvoiceOverrideInput(
                    po_id="PO-005",
                    supplier_id="SUP-007",
                    invoice_amount=9403.50,
                    currency="EGP",
                    extracted_confidence=0.95,
                    line_items=[InvoiceLineInput(sku="SKU-014", quantity=100, unit_price=94.035)],
                ),
            )
        )
        # Note: unit_price_variance (94.035 vs 94.03) still surfaces unit price review cleanly,
        # while header tolerance permission itself was authorized for EMP-010!
        assert fin_tol.status != "blocked"

    def test_unit_price_variance_unexpected_sku_and_duplicate_invoice_lines(self, monkeypatch):
        """Line-level unit price changes, unexpected SKUs, and duplicate SKUs are caught."""
        real_loader = load_dataset_records
        monkeypatch.setattr(
            invoice_tools,
            "load_dataset_records",
            lambda name: [r for r in real_loader(name) if r.get("invoice_id") != "INV-005"] if name == "invoices" else real_loader(name),
        )
        unit_var = reconcile_supplier_invoice(
            ReconcileInvoiceInput(
                invoice_id="INV-PRICE-005",
                caller_roles=["Accounts Payable"],
                invoice_data=InvoiceOverrideInput(
                    po_id="PO-005",
                    supplier_id="SUP-007",
                    invoice_amount=9403.00,
                    currency="EGP",
                    extracted_confidence=0.95,
                    # Exact total 9403.00 achieved by altered qty*price -> must NOT pass!
                    line_items=[InvoiceLineInput(sku="SKU-014", quantity=50, unit_price=188.06)],
                ),
            )
        )
        assert unit_var.status == "needs_review"
        assert unit_var.error_code == "UNIT_PRICE_VARIANCE"
        assert "SKU-014" in unit_var.data["unit_price_variances"]
        assert unit_var.data["line_variances"][0]["unit_price_variance"] == 94.03

        extra_sku = reconcile_supplier_invoice(
            ReconcileInvoiceInput(
                invoice_id="INV-EXTRA-005",
                caller_roles=["Accounts Payable"],
                invoice_data=InvoiceOverrideInput(
                    po_id="PO-005",
                    supplier_id="SUP-007",
                    invoice_amount=9403.00,
                    currency="EGP",
                    extracted_confidence=0.95,
                    line_items=[
                        InvoiceLineInput(sku="SKU-014", quantity=100, unit_price=94.03),
                        InvoiceLineInput(sku="SKU-999", quantity=1, unit_price=0.0),
                    ],
                ),
            )
        )
        assert extra_sku.status == "needs_review"
        assert extra_sku.error_code == "UNEXPECTED_INVOICE_LINE"
        assert "SKU-999" in extra_sku.data["unexpected_invoice_skus"]

        dup_line = reconcile_supplier_invoice(
            ReconcileInvoiceInput(
                invoice_id="INV-DUPLINE-005",
                caller_roles=["Accounts Payable"],
                invoice_data=InvoiceOverrideInput(
                    po_id="PO-005",
                    supplier_id="SUP-007",
                    invoice_amount=9403.00,
                    currency="EGP",
                    extracted_confidence=0.95,
                    line_items=[
                        InvoiceLineInput(sku="SKU-014", quantity=50, unit_price=94.03),
                        InvoiceLineInput(sku="SKU-014", quantity=50, unit_price=94.03),
                    ],
                ),
            )
        )
        assert dup_line.status == "needs_review"
        assert "SKU-014" in dup_line.data["duplicate_invoice_lines"]

    def test_duplicate_goods_receipt_deduplicated_and_split_receipts_summed(self, monkeypatch):
        """Duplicate receipt_id is deduplicated (not doubled) while distinct split receipts sum cleanly."""
        real_loader = load_dataset_records

        def with_duplicate_gr(name: str):
            rows = list(real_loader(name))
            if name == "goods_receipts":
                # Duplicate exact GR-005-1 row
                dup = dict(next(r for r in rows if r["receipt_id"] == "GR-005-1"))
                rows.append(dup)
            return rows

        monkeypatch.setattr(invoice_tools, "load_dataset_records", with_duplicate_gr)
        res_dup = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert res_dup.status == "needs_review"
        assert res_dup.error_code == "DUPLICATE_RECEIPT"
        assert res_dup.data["line_variances"][0]["received_quantity"] == 100
        assert "GR-005-1" in res_dup.data["duplicate_receipts"]

        def with_split_gr(name: str):
            rows = list(real_loader(name))
            if name == "goods_receipts":
                rows = [r for r in rows if r["po_id"] != "PO-005"]
                rows.append({
                    "receipt_id": "GR-005-A",
                    "po_id": "PO-005",
                    "sku": "SKU-014",
                    "received_quantity": "60",
                    "received_date": "2026-11-10",
                })
                rows.append({
                    "receipt_id": "GR-005-B",
                    "po_id": "PO-005",
                    "sku": "SKU-014",
                    "received_quantity": "40",
                    "received_date": "2026-11-11",
                })
            return rows

        monkeypatch.setattr(invoice_tools, "load_dataset_records", with_split_gr)
        res_split = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert res_split.status == "success"
        assert res_split.data["line_variances"][0]["received_quantity"] == 100
        assert res_split.data["line_variances"][0]["receipt_ids"] == ["GR-005-A", "GR-005-B"]

    def test_duplicate_invoice_duplicate_payment_and_partial_payment_protection(self, monkeypatch):
        """Detect duplicate invoices, partial payments, and duplicate payments cleanly."""
        real_loader = load_dataset_records

        # Duplicate fingerprint override matching INV-005 (PO-005, SUP-007, 9403.00 EGP)
        dup_fp = reconcile_supplier_invoice(
            ReconcileInvoiceInput(
                invoice_id="INV-DUP-005",
                caller_roles=["Accounts Payable"],
                invoice_data=InvoiceOverrideInput(
                    po_id="PO-005",
                    supplier_id="SUP-007",
                    invoice_amount=9403.0,
                    currency="EGP",
                    extracted_confidence=0.95,
                ),
            )
        )
        assert dup_fp.status == "blocked"
        assert dup_fp.error_code == "DUPLICATE_INVOICE"
        assert "INV-005" in dup_fp.data["duplicate_invoices"]

        # Duplicate payment rows on INV-005
        def with_dup_payment(name: str):
            rows = list(real_loader(name))
            if name == "payments":
                rows.append({
                    "payment_id": "PAY-999",
                    "invoice_id": "INV-005",
                    "supplier_id": "SUP-007",
                    "amount": "9403.0",
                    "currency": "EGP",
                    "payment_date": "2026-11-26",
                    "status": "pending",
                })
            return rows

        monkeypatch.setattr(invoice_tools, "load_dataset_records", with_dup_payment)
        dup_pay = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert dup_pay.status == "blocked"
        assert dup_pay.error_code == "DUPLICATE_PAYMENT"

        # Partial payment on INV-005
        def with_partial_payment(name: str):
            rows = list(real_loader(name))
            if name == "payments":
                rows = [r for r in rows if r["invoice_id"] != "INV-005"]
                rows.append({
                    "payment_id": "PAY-PART-1",
                    "invoice_id": "INV-005",
                    "supplier_id": "SUP-007",
                    "amount": "4000.0",
                    "currency": "EGP",
                    "payment_date": "2026-11-15",
                    "status": "completed",
                })
            return rows

        monkeypatch.setattr(invoice_tools, "load_dataset_records", with_partial_payment)
        partial = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert partial.status == "needs_review"
        assert partial.error_code == "PARTIAL_PAYMENT"
        assert partial.data["paid_amount"] == 4000.0

    def test_confidence_threshold_080_and_missing_confidence_review(self, monkeypatch):
        """Missing confidence and < 0.80 confidence require review; >= 0.80 passes cleanly."""
        real_loader = load_dataset_records
        monkeypatch.setattr(
            invoice_tools,
            "load_dataset_records",
            lambda name: [r for r in real_loader(name) if r.get("invoice_id") != "INV-005"] if name == "invoices" else real_loader(name),
        )
        missing_conf = reconcile_supplier_invoice(
            ReconcileInvoiceInput(
                invoice_id="INV-NOCONF-005",
                caller_roles=["Accounts Payable"],
                invoice_data=InvoiceOverrideInput(
                    po_id="PO-005",
                    supplier_id="SUP-007",
                    invoice_amount=9403.00,
                    currency="EGP",
                    status="matched",
                    extracted_confidence=None,
                    line_items=[InvoiceLineInput(sku="SKU-014", quantity=100, unit_price=94.03)],
                ),
            )
        )
        assert missing_conf.status == "needs_review"
        assert missing_conf.error_code == "MISSING_EXTRACTED_CONFIDENCE"

        low_conf = reconcile_supplier_invoice(
            ReconcileInvoiceInput(
                invoice_id="INV-LOWCONF-005",
                caller_roles=["Accounts Payable"],
                invoice_data=InvoiceOverrideInput(
                    po_id="PO-005",
                    supplier_id="SUP-007",
                    invoice_amount=9403.00,
                    currency="EGP",
                    status="matched",
                    extracted_confidence=0.79,
                    line_items=[InvoiceLineInput(sku="SKU-014", quantity=100, unit_price=94.03)],
                ),
            )
        )
        assert low_conf.status == "needs_review"
        assert low_conf.error_code == "LOW_CONFIDENCE_EXTRACTION"
        assert low_conf.data["confidence_threshold_used"] == 0.80

        clean_080 = reconcile_supplier_invoice(
            ReconcileInvoiceInput(
                invoice_id="INV-CLEAN-080",
                caller_roles=["Accounts Payable"],
                invoice_data=InvoiceOverrideInput(
                    po_id="PO-005",
                    supplier_id="SUP-007",
                    invoice_amount=9403.00,
                    currency="EGP",
                    status="matched",
                    extracted_confidence=0.80,
                    line_items=[InvoiceLineInput(sku="SKU-014", quantity=100, unit_price=94.03)],
                ),
            )
        )
        # M4.3c: InvoiceOverrideInput alone cannot establish approval without a persisted approved review.
        assert clean_080.status == "needs_review"
        assert clean_080.error_code == "REVIEW_REQUIRED"
        assert clean_080.data["review_status"] == "needs_review"
        assert clean_080.data["low_confidence_extraction"] is False

    def test_non_finite_and_boolean_override_inputs_rejected_by_schema(self):
        """NaN/Inf/bool values in invoice override or tolerance fail schema validation cleanly."""
        with pytest.raises(ValidationError):
            InvoiceOverrideInput(po_id="PO-005", invoice_amount=float("nan"))
        with pytest.raises(ValidationError):
            InvoiceOverrideInput(po_id="PO-005", invoice_amount=True)
        with pytest.raises(ValidationError):
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Finance Manager"], amount_tolerance=float("inf"))

    def test_duplicate_request_detected_in_session_audit_log(self):
        """Repeating reconciliation in the same session surfaces duplicate_request_detected."""
        first = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert first.data["duplicate_request_detected"] is False
        second = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert second.data["duplicate_request_detected"] is True

    def test_po_missing_or_unattributed_approver_flagged(self, monkeypatch):
        """PO marked received/approved without valid active manager approver is flagged for review."""
        real_loader = load_dataset_records

        def without_approver(name: str):
            rows = [dict(r) for r in real_loader(name)]
            if name == "purchase_orders":
                for r in rows:
                    if r.get("po_id") == "PO-005":
                        r["approved_by"] = ""
            return rows

        monkeypatch.setattr(invoice_tools, "load_dataset_records", without_approver)
        res = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert res.status == "needs_review"
        assert res.data["po_approval_verified"] is False
        assert any("missing 'approved_by'" in r for r in res.data["review_reasons"])


class TestPurchaseOrderStatusAllowlist:
    """Final M2 Hardening — Explicit approved-status allowlist for Purchase Orders."""

    @staticmethod
    def _patch_po005(monkeypatch, *, status_value, approved_by="EMP-025"):
        real_loader = load_dataset_records

        def custom_loader(name: str):
            rows = [dict(r) for r in real_loader(name)]
            if name == "purchase_orders":
                for r in rows:
                    if r.get("po_id") == "PO-005":
                        r["status"] = status_value
                        r["approved_by"] = approved_by
            return rows

        monkeypatch.setattr(invoice_tools, "load_dataset_records", custom_loader)

    def test_approved_status_with_valid_active_manager_passes(self, monkeypatch):
        """Allowlisted PO status 'approved' with valid active manager EMP-025 reconciles cleanly."""
        self._patch_po005(monkeypatch, status_value="approved", approved_by="EMP-025")
        res = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert res.status == "success"
        assert res.approval_required is False
        assert res.error_code is None
        assert res.data["po_status"] == "approved"
        assert res.data["po_approved_by"] == "EMP-025"
        assert res.data["po_approval_verified"] is True

    def test_received_status_with_valid_active_manager_passes(self):
        """Allowlisted real dataset PO-005 status 'received' with active manager EMP-025 passes."""
        res = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert res.status == "success"
        assert res.approval_required is False
        assert res.error_code is None
        assert res.data["po_status"] == "received"
        assert res.data["po_approved_by"] == "EMP-025"
        assert res.data["po_approval_verified"] is True

    @pytest.mark.parametrize("non_approved_status", ["draft", "pending_approval", "rejected"])
    def test_known_non_approved_statuses_require_review_and_stay_unverified(
        self, monkeypatch, non_approved_status
    ):
        """Each known non-approved PO status fails approver verification even if approved_by is set."""
        self._patch_po005(monkeypatch, status_value=non_approved_status, approved_by="EMP-025")
        res = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert res.status == "needs_review"
        assert res.approval_required is True
        assert res.data["po_status"] == non_approved_status
        assert res.data["po_approval_verified"] is False
        assert res.error_code == "RECONCILIATION_REVIEW_REQUIRED"
        assert any(
            "non-approved status" in r and non_approved_status in r
            for r in res.data["review_reasons"]
        )

    @pytest.mark.parametrize("unknown_status", ["cancelled", "on_hold", "approved_pending", "archived"])
    def test_unknown_or_malformed_po_status_returns_distinct_unknown_po_status(
        self, monkeypatch, unknown_status
    ):
        """Unknown or malformed PO status is never treated as approved and emits UNKNOWN_PO_STATUS."""
        self._patch_po005(monkeypatch, status_value=unknown_status, approved_by="EMP-025")
        res = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert res.status == "needs_review"
        assert res.approval_required is True
        assert res.data["po_approval_verified"] is False
        assert res.error_code == "UNKNOWN_PO_STATUS"
        assert any(
            "unknown or malformed status" in r and unknown_status in r
            for r in res.data["review_reasons"]
        )

    @pytest.mark.parametrize("blank_status", ["", "   ", None])
    def test_blank_or_missing_po_status_returns_unknown_po_status(
        self, monkeypatch, blank_status
    ):
        """Blank or None PO status fails closed with unverified approval and UNKNOWN_PO_STATUS."""
        self._patch_po005(monkeypatch, status_value=blank_status, approved_by="EMP-025")
        res = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert res.status == "needs_review"
        assert res.approval_required is True
        assert res.data["po_approval_verified"] is False
        assert res.error_code == "UNKNOWN_PO_STATUS"
        assert any("blank or missing status" in r for r in res.data["review_reasons"])

    def test_approved_status_with_missing_approver_flagged(self, monkeypatch):
        """PO with status='approved' but blank approved_by requires review and stays unverified."""
        self._patch_po005(monkeypatch, status_value="approved", approved_by="")
        res = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert res.status == "needs_review"
        assert res.approval_required is True
        assert res.data["po_status"] == "approved"
        assert res.data["po_approval_verified"] is False
        assert any("missing 'approved_by'" in r for r in res.data["review_reasons"])

    def test_approved_status_with_inactive_or_non_manager_approver_flagged(self, monkeypatch):
        """PO with status='approved' rejects inactive approver, unknown approver, and non-manager."""
        # Non-manager active employee EMP-001 (role='employee')
        self._patch_po005(monkeypatch, status_value="approved", approved_by="EMP-001")
        non_mgr = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert non_mgr.status == "needs_review"
        assert non_mgr.approval_required is True
        assert non_mgr.data["po_approval_verified"] is False
        assert any("non-manager role" in r for r in non_mgr.data["review_reasons"])

        # Inactive manager profile
        self._patch_po005(monkeypatch, status_value="approved", approved_by="EMP-025")
        monkeypatch.setattr(
            invoice_tools,
            "lookup_employee_profile",
            lambda emp_id: {
                "employee_id": emp_id,
                "department_id": "DPT-01",
                "role": "manager",
                "active": False,
            },
        )
        inactive_mgr = reconcile_supplier_invoice(
            ReconcileInvoiceInput(invoice_id="INV-005", caller_roles=["Accounts Payable"])
        )
        assert inactive_mgr.status == "needs_review"
        assert inactive_mgr.approval_required is True
        assert inactive_mgr.data["po_approval_verified"] is False
        assert any("missing or inactive" in r for r in inactive_mgr.data["review_reasons"])
