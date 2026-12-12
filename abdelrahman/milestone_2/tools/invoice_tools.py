"""
Milestone 2 — Supplier Invoice Reconciliation Tool
==================================================
Implements ``reconcile_supplier_invoice`` performing deterministic 3-way
reconciliation across:
    1. Supplier invoice (``invoices.csv`` or caller-supplied extracted payload)
    2. Purchase order & lines (``purchase_orders.csv``, ``purchase_order_lines.csv``)
    3. Goods receipts (``goods_receipts.csv``)
enriched with ``suppliers.csv``, ``products.csv``, ``documents.csv``,
``payments.csv``, and ``employees.csv``.

Totals matching alone NEVER marks an invoice valid; supplier mismatches,
unapproved/rejected POs, unverified PO approvers, missing/partial/over/duplicate
goods receipts, line-level price/quantity variances, currency mismatches,
already-paid/duplicate payments, duplicate invoices, low/missing extraction
confidence (< 0.80), and source discrepancy flags are all evaluated explicitly.

Owner: Abdelrahman Rizk
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from typing import TYPE_CHECKING, Any, Optional

from abdelrahman.milestone_1.schemas.m1_schemas import (
    CitationEvidence,
    ToolStandardResponse,
)
from abdelrahman.milestone_1.tools.document_tools import CONFIDENCE_REVIEW_THRESHOLD
from abdelrahman.milestone_1.utils.audit_logger import (
    get_audit_records,
    log_tool_execution,
)
from abdelrahman.milestone_1.utils.auth_helpers import (
    AuthResolution,
    lookup_employee_profile,
    resolve_identity_context,
)
from abdelrahman.milestone_1.utils.dataset_loader import (
    load_dataset_records,
    normalize_text,
    parse_finite_float,
)
from abdelrahman.milestone_2.schemas.invoice_schemas import (
    LineVariance,
    ReconcileInvoiceInput,
    ReconciliationResult,
)

if TYPE_CHECKING:
    from shared.hr_support.hr.core import CallerContext

    from abdelrahman.milestone_4.document_review import (
        ApprovedInvoiceReview,
        DocumentReviewService,
    )


_EXPECTED_DATASET_CURRENCY = "EGP"
_APPROVED_PO_STATUSES = frozenset({"approved", "received"})
_KNOWN_NON_APPROVED_PO_STATUSES = frozenset({"draft", "pending_approval", "rejected"})
_ALLOWED_RECON_ROLES: set[str] = {
    "accounts payable",
    "finance",
    "finance manager",
    "cfo",
    "procurement",
    "procurement officer",
    "procurement manager",
    "admin",
    "manager",
    "approver",
}
_FINANCE_TOLERANCE_ROLES: set[str] = {
    "finance manager",
    "cfo",
    "manager",
    "approver",
}


def _index_first_by_key(
    records: list[dict[str, str]], key_field: str
) -> dict[str, dict[str, str]]:
    indexed: dict[str, dict[str, str]] = {}
    for row in records:
        key = (row.get(key_field) or "").strip().upper()
        if key and key not in indexed:
            indexed[key] = row
    return indexed


def _group_by_key(
    records: list[dict[str, str]], key_field: str
) -> dict[str, list[dict[str, str]]]:
    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in records:
        key = (row.get(key_field) or "").strip().upper()
        if key:
            grouped[key].append(row)
    return grouped


def _finalize_invoice_response(
    *,
    correlation_id: str,
    params: ReconcileInvoiceInput,
    auth_res: AuthResolution,
    status: str,
    summary: str,
    data: dict[str, Any],
    validation_messages: list[str],
    evidence: list[CitationEvidence],
    approval_required: bool,
    error_code: Optional[str] = None,
    audit_metadata: Optional[dict[str, Any]] = None,
    identity_authorized: bool = True,
) -> ToolStandardResponse:
    """Build ``ToolStandardResponse``, append structured audit record, and return."""
    data_payload = dict(data)
    data_payload.setdefault("auth_verified", auth_res.auth_verified)
    data_payload.setdefault("auth_state", auth_res.auth_state)
    if error_code:
        data_payload.setdefault("error_code", error_code)

    response = ToolStandardResponse(
        status=status,  # type: ignore[arg-type]
        summary=summary,
        data=data_payload,
        validation_messages=validation_messages,
        evidence=evidence,
        constraints=[],
        approval_required=approval_required,
        error_code=error_code,
        correlation_id=correlation_id,
    )

    meta: dict[str, Any] = {
        "invoice_id": params.invoice_id.strip().upper(),
        "auth_verified": auth_res.auth_verified,
        "auth_state": auth_res.auth_state,
    }
    if audit_metadata:
        meta.update(audit_metadata)

    audit_roles = (
        auth_res.effective_roles if identity_authorized else params.caller_roles
    )
    log_tool_execution(
        correlation_id=correlation_id,
        tool_name="reconcile_supplier_invoice",
        caller_roles=audit_roles,
        actor_id=auth_res.actor_id,
        auth_verified=auth_res.auth_verified,
        status=response.status,
        error_code=response.error_code,
        summary=response.summary,
        inputs=params.model_dump(mode="json"),
        outputs=response.model_dump(mode="json"),
        audit_metadata=meta,
    )
    return response


def _authorize_invoice_reconciliation(
    params: ReconcileInvoiceInput,
) -> tuple[AuthResolution, bool, Optional[str], list[str]]:
    """
    Resolve caller identity for invoice reconciliation.

    - Standard zero-tolerance read reconciliation tolerates ``missing_auth_context``
      with ``auth_verified=False`` purely as audit identity metadata (never granting
      privileged finance approvals).
    - Explicitly unverified ``AuthContext(verified=False)`` or empty verified RBAC
      roles are always blocked.
    - Non-zero ``amount_tolerance > 0`` relaxes ``POL-007`` exact matching and is a
      restricted Finance operation requiring verified Finance Manager / CFO
      ``AuthContext`` backed by an active Finance record in ``employees.csv``.
    """
    requires_finance_tolerance = params.amount_tolerance > 0.0
    auth_res = resolve_identity_context(
        params.caller_roles,
        params.auth_context,
        allow_unverified_fallback=not requires_finance_tolerance,
    )
    if not auth_res.allowed:
        return (
            auth_res,
            False,
            auth_res.error_code or "UNVERIFIED_AUTH_CONTEXT",
            list(auth_res.warnings),
        )

    actor_profile = (
        lookup_employee_profile(auth_res.actor_id)
        if auth_res.auth_verified
        else None
    )
    if actor_profile is not None and not actor_profile["active"]:
        return (
            auth_res,
            False,
            "INACTIVE_ACTOR",
            list(auth_res.warnings)
            + [
                f"Authenticated actor '{auth_res.actor_id}' is marked inactive in employees.csv."
            ],
        )

    if requires_finance_tolerance:
        if not auth_res.auth_verified or auth_res.auth_state != "verified":
            return (
                auth_res,
                False,
                "MISSING_AUTH_CONTEXT",
                list(auth_res.warnings)
                + [
                    "Non-zero amount_tolerance overrides exact POL-007 matching and requires "
                    "a verified Finance Manager / CFO AuthContext."
                ],
            )
        if actor_profile is None:
            return (
                auth_res,
                False,
                "FORBIDDEN",
                list(auth_res.warnings)
                + [
                    "Finance tolerance override requires an active Finance actor in employees.csv "
                    "(no separate admin/service registry exists)."
                ],
            )
        trusted = {normalize_text(r) for r in auth_res.trusted_roles if normalize_text(r)}
        if (
            actor_profile["department_domain"] != "finance"
            or actor_profile["role"] not in {"manager", "approver"}
            or not (trusted & _FINANCE_TOLERANCE_ROLES)
        ):
            return (
                auth_res,
                False,
                "FORBIDDEN",
                list(auth_res.warnings)
                + [
                    "FORBIDDEN: Non-zero amount_tolerance requires a verified active Finance Manager "
                    "(DPT-04) or CFO."
                ],
            )
        return auth_res, True, None, list(auth_res.warnings)

    if auth_res.auth_state == "verified":
        trusted = {normalize_text(r) for r in auth_res.trusted_roles if normalize_text(r)}
        if not (trusted & _ALLOWED_RECON_ROLES):
            return (
                auth_res,
                False,
                "FORBIDDEN",
                list(auth_res.warnings)
                + [
                    f"FORBIDDEN: Verified roles {auth_res.trusted_roles} lack invoice reconciliation permission."
                ],
            )
        # If caller only possesses generic manager/approver/admin role, bind to active employees.csv
        specific_recon_roles = trusted - {"manager", "approver", "admin"}
        if not specific_recon_roles:
            if (
                actor_profile is None
                or actor_profile["department_domain"] not in {"finance", "procurement"}
            ):
                return (
                    auth_res,
                    False,
                    "FORBIDDEN",
                    list(auth_res.warnings)
                    + [
                        "FORBIDDEN: Generic 'manager'/'approver'/'admin' roles require an active "
                        "Finance or Procurement affiliation in employees.csv for invoice reconciliation."
                    ],
                )

    return auth_res, True, None, list(auth_res.warnings)


def _evaluate_payments(
    inv_id: str,
    invoice_amount: float,
    inv_status: str,
    amount_tolerance: float,
) -> dict[str, Any]:
    """
    Inspect ``payments.csv`` for *inv_id* to detect paid invoices, partial
    payments, duplicate payment attempts, and discrepancy-paid conflicts.
    """
    rows = [
        r
        for r in load_dataset_records("payments")
        if (r.get("invoice_id") or "").strip().upper() == inv_id
    ]
    payment_ids: list[str] = []
    seen_payment_ids: set[str] = set()
    duplicate_payments: list[str] = []
    paid_amount = 0.0
    pending_amount = 0.0
    active_payment_rows = 0
    parse_error: Optional[str] = None
    messages: list[str] = []

    for row in rows:
        pid = (row.get("payment_id") or "").strip()
        p_amt, err = parse_finite_float(
            row.get("amount"), field_name=f"payments[{pid or inv_id}].amount", min_value=0.0
        )
        if err is not None or p_amt is None:
            parse_error = err or f"Invalid payment amount on '{pid or inv_id}'."
            break
        p_status = normalize_text(row.get("status") or row.get("payment_status"))
        if pid:
            payment_ids.append(pid)
            if pid.upper() in seen_payment_ids:
                duplicate_payments.append(pid)
            seen_payment_ids.add(pid.upper())
        if p_status not in {"failed", "cancelled", "void"}:
            active_payment_rows += 1
        if p_status == "completed":
            paid_amount += p_amt
        elif p_status == "pending":
            pending_amount += p_amt

    paid_amount = round(paid_amount, 2)
    pending_amount = round(pending_amount, 2)

    if active_payment_rows > 1 and not duplicate_payments:
        duplicate_payments.extend(payment_ids)
    if duplicate_payments:
        messages.append(
            f"Duplicate or multiple payment records found for invoice '{inv_id}': "
            f"{sorted(set(duplicate_payments))}."
        )

    inv_status_norm = normalize_text(inv_status)
    rounded_inv = round(invoice_amount, 2)
    overpaid = paid_amount > rounded_inv + amount_tolerance and paid_amount > 0
    partially_paid = (
        0.0 < paid_amount
        and (paid_amount + amount_tolerance) < rounded_inv
        and not duplicate_payments
    )

    if duplicate_payments:
        payment_status = "duplicate"
    elif paid_amount > 0 and partially_paid:
        payment_status = "partial"
    elif paid_amount > 0:
        payment_status = "completed"
    elif pending_amount > 0:
        payment_status = "pending"
    else:
        payment_status = "unpaid"

    if overpaid:
        messages.append(
            f"Completed payments total {paid_amount:,.2f} exceeds invoice amount {rounded_inv:,.2f}."
        )
    if partially_paid:
        messages.append(
            f"Invoice '{inv_id}' has partial completed payment {paid_amount:,.2f} "
            f"of {rounded_inv:,.2f}; remaining settlement requires review."
        )
    if (
        payment_status == "pending"
        and abs(pending_amount - rounded_inv) > amount_tolerance
    ):
        messages.append(
            f"Pending payment total ({pending_amount:,.2f}) differs from invoice amount ({rounded_inv:,.2f})."
        )

    # Discrepancy invoice with completed payment is a critical POL-007 review escalation
    paid_with_discrepancy = (
        inv_status_norm == "discrepancy" and paid_amount > 0
    )
    if paid_with_discrepancy:
        messages.append(
            f"Completed payment {paid_amount:,.2f} recorded for invoice '{inv_id}' despite "
            "source status='discrepancy' (POL-007 escalation required)."
        )

    already_paid_blocked = (
        inv_status_norm == "paid"
        or (payment_status == "completed" and inv_status_norm != "discrepancy")
    )
    if inv_status_norm == "paid" and payment_status == "pending":
        messages.append(
            f"Invoice '{inv_id}' is marked status='paid' in invoices.csv while payments.csv "
            f"still shows pending payment(s) {payment_ids} (blocked against re-payment)."
        )
    elif inv_status_norm == "paid" or (
        payment_status == "completed" and inv_status_norm != "discrepancy"
    ):
        messages.append(
            f"Invoice '{inv_id}' is already paid/settled (invoice_status='{inv_status}', "
            f"payment_status='{payment_status}', paid_amount={paid_amount:,.2f}); "
            "blocked from treating as a new payable invoice."
        )

    return {
        "parse_error": parse_error,
        "payment_status": payment_status,
        "paid_amount": paid_amount,
        "pending_payment_amount": pending_amount,
        "payment_ids": payment_ids,
        "duplicate_payments": sorted(set(duplicate_payments)),
        "partially_paid": partially_paid,
        "overpaid": overpaid,
        "paid_with_discrepancy": paid_with_discrepancy,
        "already_paid_blocked": already_paid_blocked,
        "messages": messages,
    }


def _map_approved_effective_data(
    *,
    approved: "ApprovedInvoiceReview",
    inv_id: str,
    base_inv_row: dict[str, Any],
    pos_by_id: dict[str, dict[str, str]],
    suppliers_by_id: dict[str, dict[str, str]],
    products_by_sku: dict[str, dict[str, str]],
) -> tuple[dict[str, Any], Optional[str], Optional[str], list[str]]:
    """
    Safely map ``ApprovedInvoiceReview.effective_data`` into ``inv_row``.

    Never uses ``original_extracted``, never assumes ``supplier_name == supplier_id``
    or ``po_reference == po_id``, and never fabricates SKUs.
    """
    eff = approved.effective_data
    mapped = dict(base_inv_row)
    reasons: list[str] = []
    err_code: Optional[str] = None

    def _set_err(code: str, msg: str) -> None:
        nonlocal err_code
        if err_code is None:
            err_code = code
        reasons.append(msg)

    # 1. invoice_number cross-check
    eff_inv_num = eff.get("invoice_number")
    if isinstance(eff_inv_num, str) and eff_inv_num.strip():
        if eff_inv_num.strip().upper() != inv_id:
            _set_err(
                "INVOICE_NUMBER_MISMATCH",
                f"Approved review effective_data invoice_number does not match '{inv_id}'.",
            )

    # 2. supplier_name -> unique active supplier_id via suppliers.csv
    eff_supplier_name = eff.get("supplier_name")
    if isinstance(eff_supplier_name, str) and eff_supplier_name.strip():
        target_name = normalize_text(eff_supplier_name)
        active_matches = [
            row
            for row in suppliers_by_id.values()
            if normalize_text(row.get("supplier_name")) == target_name
            and normalize_text(row.get("active")) == "true"
        ]
        if len(active_matches) == 1:
            mapped["supplier_id"] = (active_matches[0].get("supplier_id") or "").strip().upper()
        elif len(active_matches) > 1:
            _set_err(
                "AMBIGUOUS_SUPPLIER",
                "Approved review supplier_name matches multiple active suppliers in suppliers.csv.",
            )
        else:
            _set_err(
                "SUPPLIER_MAPPING_ERROR",
                "Approved review supplier_name did not resolve to an active supplier in suppliers.csv.",
            )

    # 3. po_reference -> authoritative purchase_orders.csv lookup
    eff_po_ref = eff.get("po_reference")
    if isinstance(eff_po_ref, str) and eff_po_ref.strip():
        po_key = eff_po_ref.strip().upper()
        po_row = pos_by_id.get(po_key)
        if po_row is None:
            _set_err(
                "INVALID_PO_MAPPING",
                f"Approved review po_reference '{po_key}' was not found in purchase_orders.csv.",
            )
        else:
            mapped["po_id"] = po_key

    # 4. contract_reference -> evidence only (never replaces PO/GR validation)
    raw_contract_ref = eff.get("contract_reference")
    contract_ref = (
        raw_contract_ref.strip()
        if isinstance(raw_contract_ref, str) and raw_contract_ref.strip()
        else None
    )

    # 5. total_amount -> finite, non-negative float
    if eff.get("total_amount") is not None:
        raw_total = eff.get("total_amount")
        if isinstance(raw_total, bool):
            _set_err(
                "INVALID_EFFECTIVE_DATA",
                "Approved review total_amount must be numeric, not boolean.",
            )
        else:
            parsed_total, total_err = parse_finite_float(
                raw_total, field_name="effective_data.total_amount", min_value=0.0
            )
            if total_err is not None or parsed_total is None:
                _set_err(
                    "INVALID_EFFECTIVE_DATA",
                    "Approved review total_amount is invalid or negative.",
                )
            else:
                mapped["invoice_amount"] = float(parsed_total)

    # 6. currency
    eff_currency = eff.get("currency")
    if isinstance(eff_currency, str) and eff_currency.strip():
        mapped["currency"] = eff_currency.strip().upper()

    # 7. line_items -> validate structure/quantities and resolve product_name uniquely
    eff_lines = eff.get("line_items")
    if isinstance(eff_lines, list) and eff_lines:
        products_by_name: dict[str, list[dict[str, str]]] = defaultdict(list)
        for prod in products_by_sku.values():
            if normalize_text(prod.get("active")) == "true":
                pname = normalize_text(prod.get("product_name"))
                if pname:
                    products_by_name[pname].append(prod)

        normalized_lines: list[dict[str, Any]] = []
        for idx, item in enumerate(eff_lines):
            if not isinstance(item, dict):
                _set_err(
                    "INVALID_LINE_ITEM",
                    f"Approved review line_items[{idx}] must be an object.",
                )
                continue

            raw_qty = item.get("quantity")
            if isinstance(raw_qty, bool):
                _set_err(
                    "INVALID_LINE_ITEM",
                    f"Approved review line_items[{idx}] quantity must be numeric.",
                )
                continue
            qty_f, qty_err = parse_finite_float(
                raw_qty, field_name=f"effective_data.line_items[{idx}].quantity", min_value=0.0
            )
            if qty_err is not None or qty_f is None or not qty_f.is_integer():
                _set_err(
                    "INVALID_LINE_ITEM",
                    f"Approved review line_items[{idx}] quantity must be a non-negative integer.",
                )
                continue

            raw_price = item.get("unit_price")
            if raw_price is None or isinstance(raw_price, bool):
                _set_err(
                    "INVALID_LINE_ITEM",
                    f"Approved review line_items[{idx}] unit_price must be a finite number.",
                )
                continue
            price_f, price_err = parse_finite_float(
                raw_price, field_name=f"effective_data.line_items[{idx}].unit_price", min_value=0.0
            )
            if price_err is not None or price_f is None:
                _set_err(
                    "INVALID_LINE_ITEM",
                    f"Approved review line_items[{idx}] unit_price is invalid.",
                )
                continue

            raw_sku = item.get("sku")
            resolved_sku: Optional[str] = None
            if isinstance(raw_sku, str) and raw_sku.strip():
                candidate_sku = raw_sku.strip().upper()
                if candidate_sku not in products_by_sku:
                    _set_err(
                        "INVALID_LINE_ITEM",
                        f"Approved review line_items[{idx}] SKU '{candidate_sku}' does not exist in products.csv.",
                    )
                    continue
                resolved_sku = candidate_sku
            else:
                raw_pname = item.get("product_name") or item.get("description") or item.get("name")
                if not isinstance(raw_pname, str) or not raw_pname.strip():
                    _set_err(
                        "INVALID_LINE_ITEM",
                        f"Approved review line_items[{idx}] is missing both sku and product_name.",
                    )
                    continue
                matches = products_by_name.get(normalize_text(raw_pname), [])
                if len(matches) != 1:
                    _set_err(
                        "INVALID_LINE_ITEM",
                        f"Approved review line_items[{idx}] product_name could not be uniquely resolved in products.csv.",
                    )
                    continue
                resolved_sku = (matches[0].get("sku") or "").strip().upper()

            normalized_lines.append(
                {
                    "sku": resolved_sku,
                    "quantity": int(qty_f),
                    "unit_price": float(price_f),
                }
            )

        if err_code is None:
            mapped["line_items"] = normalized_lines

    return mapped, contract_ref, err_code, reasons


def _validate_effective_confidence(
    raw_confidence: Any,
) -> tuple[Optional[float], Optional[str]]:
    """
    Validate ``effective_data["confidence_score"]`` when present.

    Returns ``(parsed_confidence, error_message)``. When ``raw_confidence is None``,
    returns ``(None, None)`` so callers preserve existing confidence behavior.
    """
    if raw_confidence is None:
        return None, None
    if isinstance(raw_confidence, bool):
        return None, "confidence_score must be numeric, not boolean."
    parsed_confidence, parse_error = parse_finite_float(
        raw_confidence,
        field_name="effective_data.confidence_score",
        min_value=0.0,
        max_value=1.0,
    )
    if parse_error is not None or parsed_confidence is None:
        return None, "confidence_score must be finite and between 0.0 and 1.0."
    return float(parsed_confidence), None


def _evaluate_persisted_review_gate(
    *,
    review_service: "DocumentReviewService",
    document_id: str,
    inv_id: str,
    caller: "CallerContext",
    base_inv_row: dict[str, Any],
    pos_by_id: dict[str, dict[str, str]],
    suppliers_by_id: dict[str, dict[str, str]],
    products_by_sku: dict[str, dict[str, str]],
) -> tuple[
    dict[str, Any],
    Optional[str],
    Optional[int],
    Optional[str],
    Optional[str],
    Optional[str],
    list[str],
    bool,
]:
    """Invoke the M4.3c review gate and validate/map ``effective_data``."""
    from abdelrahman.milestone_4.document_review import ReviewError

    try:
        approved_review = review_service.get_approved_invoice_for_reconciliation(
            document_id, inv_id, caller=caller
        )
    except ReviewError as exc:
        return (
            base_inv_row,
            None,
            None,
            None,
            None,
            exc.error_code,
            [f"Persisted document review gate failed ({exc.error_code})."],
            False,
        )

    approved_review_id = approved_review.review_id
    approved_review_version = approved_review.version
    approved_reviewer_id = approved_review.reviewer_id

    mapped_row, contract_ref_evidence, map_err_code, map_reasons = (
        _map_approved_effective_data(
            approved=approved_review,
            inv_id=inv_id,
            base_inv_row=base_inv_row,
            pos_by_id=pos_by_id,
            suppliers_by_id=suppliers_by_id,
            products_by_sku=products_by_sku,
        )
    )
    if map_err_code is not None:
        return (
            base_inv_row,
            approved_review_id,
            approved_review_version,
            approved_reviewer_id,
            contract_ref_evidence,
            map_err_code,
            map_reasons,
            False,
        )

    parsed_confidence, conf_err = _validate_effective_confidence(
        approved_review.effective_data.get("confidence_score")
    )
    if conf_err is not None:
        return (
            base_inv_row,
            approved_review_id,
            approved_review_version,
            approved_reviewer_id,
            contract_ref_evidence,
            "INVALID_EFFECTIVE_DATA",
            [f"Approved review effective_data is invalid: {conf_err}"],
            False,
        )

    if parsed_confidence is not None:
        mapped_row["extracted_confidence"] = parsed_confidence

    return (
        mapped_row,
        approved_review_id,
        approved_review_version,
        approved_reviewer_id,
        contract_ref_evidence,
        None,
        [],
        True,
    )


def reconcile_supplier_invoice(
    params: ReconcileInvoiceInput,
    *,
    review_service: Optional["DocumentReviewService"] = None,
    caller: Optional["CallerContext"] = None,
) -> ToolStandardResponse:
    """
    Reconcile a supplier invoice against its Purchase Order, PO lines,
    Goods Receipts, Payments, Suppliers, Employees, and Document metadata
    without modifying any CSV records.
    """
    correlation_id = params.correlation_id or str(uuid.uuid4())
    auth_res, identity_ok, auth_err_code, auth_warnings = (
        _authorize_invoice_reconciliation(params)
    )
    effective_roles = auth_res.effective_roles if identity_ok else params.caller_roles
    actor_id = auth_res.actor_id
    auth_verified = auth_res.auth_verified

    if not identity_ok:
        err_code = auth_err_code or "UNVERIFIED_AUTH_CONTEXT"
        summary = (
            auth_warnings[-1]
            if auth_warnings
            else f"{err_code}: Caller identity or role not permitted for invoice reconciliation."
        )
        return _finalize_invoice_response(
            correlation_id=correlation_id,
            params=params,
            auth_res=auth_res,
            status="blocked",
            summary=summary,
            data={"error_code": err_code},
            validation_messages=auth_warnings,
            evidence=[],
            approval_required=False,
            error_code=err_code,
            identity_authorized=False,
        )

    inv_id = params.invoice_id.strip().upper()
    validation_messages: list[str] = list(auth_warnings)
    if auth_res.auth_state == "missing_auth_context" and params.caller_roles:
        validation_messages.append(
            "Caller-supplied roles without verified AuthContext are logged for audit only "
            "and do not authorize financial overrides."
        )

    # Detect repeated reconciliation calls for this invoice in the current session audit log
    prior_reconciliations = [
        rec
        for rec in get_audit_records()
        if rec.tool_name == "reconcile_supplier_invoice"
        and rec.correlation_id != correlation_id
        and str((rec.audit_metadata or {}).get("invoice_id", "")).strip().upper() == inv_id
        and rec.status != "blocked"
    ]
    duplicate_request_detected = bool(prior_reconciliations)
    if duplicate_request_detected:
        validation_messages.append(
            f"Duplicate request notice: invoice '{inv_id}' was previously reconciled "
            f"{len(prior_reconciliations)} time(s) in this session audit log."
        )

    evidence: list[CitationEvidence] = []

    # 1. Load invoices.csv cleanly, checking duplicates and malformed numbers
    all_csv_invoices = load_dataset_records("invoices")
    csv_id_matches: list[dict[str, str]] = []
    parsed_csv_fingerprints: list[tuple[str, tuple[str, str, float, str]]] = []
    for row in all_csv_invoices:
        rid = (row.get("invoice_id") or "").strip().upper()
        if not rid:
            continue
        amt_val, amt_err = parse_finite_float(
            row.get("invoice_amount"),
            field_name=f"invoices[{rid}].invoice_amount",
            min_value=0.0,
        )
        if amt_err is not None or amt_val is None:
            if rid == inv_id:
                return _finalize_invoice_response(
                    correlation_id=correlation_id,
                    params=params,
                    auth_res=auth_res,
                    status="failed",
                    summary=f"INVALID_NUMERIC_DATA: {amt_err}",
                    data={"invoice_id": params.invoice_id, "error_code": "INVALID_NUMERIC_DATA"},
                    validation_messages=validation_messages + [amt_err or "Invalid invoice_amount in CSV."],
                    evidence=[],
                    approval_required=False,
                    error_code="INVALID_NUMERIC_DATA",
                )
            continue
        if rid == inv_id:
            csv_id_matches.append(row)
        fp = (
            (row.get("po_id") or "").strip().upper(),
            (row.get("supplier_id") or "").strip().upper(),
            round(amt_val, 2),
            (row.get("currency") or _EXPECTED_DATASET_CURRENCY).strip().upper(),
        )
        parsed_csv_fingerprints.append((rid, fp))

    inv_row: Optional[dict[str, Any]] = None
    using_override = params.invoice_data is not None
    duplicate_invoices: list[str] = []
    override_needs_review_flag: Optional[bool] = None

    if using_override and params.invoice_data is not None:
        override = params.invoice_data
        override_needs_review_flag = override.needs_review
        if csv_id_matches:
            duplicate_invoices.append(inv_id)
        inv_row = {
            "invoice_id": inv_id,
            "po_id": (override.po_id or "").strip().upper(),
            "supplier_id": (override.supplier_id or "").strip().upper(),
            "invoice_amount": float(override.invoice_amount),
            "currency": override.currency.strip().upper(),
            "status": override.status.strip(),
            "extracted_confidence": override.extracted_confidence,
            "line_items": [item.model_dump() for item in override.line_items],
        }
    else:
        if len(csv_id_matches) > 1:
            duplicate_invoices.append(inv_id)
        if csv_id_matches:
            csv_inv = csv_id_matches[0]
            parsed_amt, _ = parse_finite_float(
                csv_inv.get("invoice_amount"),
                field_name="invoice_amount",
                min_value=0.0,
            )
            conf_raw = (csv_inv.get("extracted_confidence") or "").strip()
            parsed_conf: Optional[float] = None
            if conf_raw:
                parsed_conf, conf_err = parse_finite_float(
                    conf_raw,
                    field_name=f"invoices[{inv_id}].extracted_confidence",
                    min_value=0.0,
                    max_value=1.0,
                )
                if conf_err:
                    return _finalize_invoice_response(
                        correlation_id=correlation_id,
                        params=params,
                        auth_res=auth_res,
                        status="failed",
                        summary=f"INVALID_NUMERIC_DATA: {conf_err}",
                        data={"invoice_id": params.invoice_id, "error_code": "INVALID_NUMERIC_DATA"},
                        validation_messages=validation_messages + [conf_err],
                        evidence=[],
                        approval_required=False,
                        error_code="INVALID_NUMERIC_DATA",
                    )
            inv_row = {
                "invoice_id": csv_inv["invoice_id"].strip(),
                "po_id": csv_inv.get("po_id", "").strip().upper(),
                "supplier_id": csv_inv.get("supplier_id", "").strip().upper(),
                "invoice_amount": float(parsed_amt or 0.0),
                "currency": (
                    csv_inv.get("currency") or _EXPECTED_DATASET_CURRENCY
                ).strip().upper(),
                "status": csv_inv.get("status", "").strip(),
                "extracted_confidence": parsed_conf,
                "line_items": [],
            }

    if inv_row is None:
        return _finalize_invoice_response(
            correlation_id=correlation_id,
            params=params,
            auth_res=auth_res,
            status="failed",
            summary=f"INVOICE_NOT_FOUND: Invoice '{params.invoice_id}' does not exist in invoices.csv.",
            data={
                "invoice_id": params.invoice_id,
                "error_code": "INVOICE_NOT_FOUND",
                "missing_records": [f"invoice:{params.invoice_id}"],
            },
            validation_messages=validation_messages
            + [f"Invoice '{params.invoice_id}' was not found."],
            evidence=[],
            approval_required=False,
            error_code="INVOICE_NOT_FOUND",
        )

    pos_by_id = _index_first_by_key(load_dataset_records("purchase_orders"), "po_id")
    po_lines_by_po = _group_by_key(load_dataset_records("purchase_order_lines"), "po_id")
    grs_by_po = _group_by_key(load_dataset_records("goods_receipts"), "po_id")
    suppliers_by_id = _index_first_by_key(load_dataset_records("suppliers"), "supplier_id")
    products_by_sku = _index_first_by_key(load_dataset_records("products"), "sku")

    missing_records: list[str] = []
    review_reasons: list[str] = []
    block_reasons: list[str] = []
    matched_fields: list[str] = []

    # Authoritative documents.csv lookup (never established by InvoiceOverrideInput)
    document_id: Optional[str] = None
    document_needs_review: Optional[bool] = override_needs_review_flag
    for doc in load_dataset_records("documents"):
        if (
            normalize_text(doc.get("document_type")) == "invoice"
            and (doc.get("related_id") or "").strip().upper() == inv_id
        ):
            document_id = doc.get("document_id", "").strip() or None
            if not using_override:
                document_needs_review = normalize_text(doc.get("needs_review")) == "true"
                if inv_row["extracted_confidence"] is None and (doc.get("confidence") or "").strip():
                    doc_conf, doc_conf_err = parse_finite_float(
                        doc.get("confidence"),
                        field_name=f"documents[{document_id}].confidence",
                        min_value=0.0,
                        max_value=1.0,
                    )
                    if doc_conf_err:
                        return _finalize_invoice_response(
                            correlation_id=correlation_id,
                            params=params,
                            auth_res=auth_res,
                            status="failed",
                            summary=f"INVALID_NUMERIC_DATA: {doc_conf_err}",
                            data={"invoice_id": inv_row["invoice_id"], "error_code": "INVALID_NUMERIC_DATA"},
                            validation_messages=validation_messages + [doc_conf_err],
                            evidence=evidence,
                            approval_required=False,
                            error_code="INVALID_NUMERIC_DATA",
                        )
                    inv_row["extracted_confidence"] = doc_conf
            evidence.append(
                CitationEvidence(
                    document_id=doc["document_id"],
                    document_title="Document Extraction Metadata",
                    chunk_id=f"{doc['document_id']}-DOC",
                    page_number=1,
                    citation_text=(
                        f"Document {doc['document_id']} ({doc['storage_url']}): "
                        f"confidence={doc['confidence']}, needs_review={doc['needs_review']}"
                    ),
                    relevance_score=1.0,
                )
            )
            break

    # M4.3c Trusted Document Review Gate
    approved_review_id: Optional[str] = None
    approved_review_version: Optional[int] = None
    approved_reviewer_id: Optional[str] = None
    gate_error_code: Optional[str] = None
    review_gate_satisfied = False
    contract_ref_evidence: Optional[str] = None

    csv_conf = inv_row["extracted_confidence"]
    csv_requires_review = (not using_override) and (
        document_needs_review is True
        or csv_conf is None
        or csv_conf < CONFIDENCE_REVIEW_THRESHOLD
    )

    if using_override:
        if review_service is not None and caller is not None and document_id is not None:
            (
                inv_row,
                approved_review_id,
                approved_review_version,
                approved_reviewer_id,
                contract_ref_evidence,
                gate_error_code,
                gate_reasons,
                review_gate_satisfied,
            ) = _evaluate_persisted_review_gate(
                review_service=review_service,
                document_id=document_id,
                inv_id=inv_id,
                caller=caller,
                base_inv_row=inv_row,
                pos_by_id=pos_by_id,
                suppliers_by_id=suppliers_by_id,
                products_by_sku=products_by_sku,
            )
            review_reasons.extend(gate_reasons)
            if review_gate_satisfied:
                matched_fields.append("persisted_document_review")
        else:
            gate_error_code = "REVIEW_REQUIRED"
            review_reasons.append(
                "Persisted approved document review is required; caller-supplied InvoiceOverrideInput cannot establish approval."
            )
    elif csv_requires_review:
        if review_service is None or caller is None or document_id is None:
            gate_error_code = "REVIEW_REQUIRED"
            review_reasons.append(
                f"Persisted approved document review is required for invoice '{inv_row['invoice_id']}' before reconciliation."
            )
        else:
            (
                inv_row,
                approved_review_id,
                approved_review_version,
                approved_reviewer_id,
                contract_ref_evidence,
                gate_error_code,
                gate_reasons,
                review_gate_satisfied,
            ) = _evaluate_persisted_review_gate(
                review_service=review_service,
                document_id=document_id,
                inv_id=inv_id,
                caller=caller,
                base_inv_row=inv_row,
                pos_by_id=pos_by_id,
                suppliers_by_id=suppliers_by_id,
                products_by_sku=products_by_sku,
            )
            review_reasons.extend(gate_reasons)
            if review_gate_satisfied:
                matched_fields.append("persisted_document_review")

    po_id = inv_row["po_id"]
    inv_supplier_id = inv_row["supplier_id"]
    invoice_amount = float(inv_row["invoice_amount"])
    inv_currency = inv_row["currency"]
    inv_status = inv_row["status"]
    extracted_confidence = inv_row["extracted_confidence"]

    # Check matching fingerprint duplicates across other invoice_ids in invoices.csv
    target_fp = (po_id, inv_supplier_id, round(invoice_amount, 2), inv_currency)
    for other_id, other_fp in parsed_csv_fingerprints:
        if other_id != inv_id and po_id and inv_supplier_id and other_fp == target_fp:
            duplicate_invoices.append(other_id)
    duplicate_invoices = sorted(set(duplicate_invoices))

    evidence.append(
        CitationEvidence(
            document_id=inv_row["invoice_id"],
            document_title="Supplier Invoice Record",
            chunk_id=f"{inv_row['invoice_id']}-INV",
            page_number=1,
            citation_text=(
                f"Invoice {inv_row['invoice_id']}: po_id={po_id or 'N/A'}, "
                f"supplier_id={inv_supplier_id or 'N/A'}, "
                f"amount={invoice_amount:,.2f} {inv_currency}, "
                f"status={inv_status}"
            ),
            relevance_score=1.0,
        )
    )
    if contract_ref_evidence:
        evidence.append(
            CitationEvidence(
                document_id=contract_ref_evidence,
                document_title="Referenced Contract (Evidence Only)",
                chunk_id=f"{contract_ref_evidence}-REF",
                page_number=1,
                citation_text=f"Contract reference '{contract_ref_evidence}' recorded from approved review.",
                relevance_score=1.0,
            )
        )

    if duplicate_invoices:
        block_reasons.append(
            f"Duplicate invoice detected for '{inv_row['invoice_id']}' matching existing "
            f"invoice record(s): {duplicate_invoices}."
        )

    # Check payments.csv for already-paid, partial, or duplicate payments
    payment_info = _evaluate_payments(
        inv_id=inv_id,
        invoice_amount=invoice_amount,
        inv_status=inv_status,
        amount_tolerance=params.amount_tolerance,
    )
    if payment_info["parse_error"]:
        return _finalize_invoice_response(
            correlation_id=correlation_id,
            params=params,
            auth_res=auth_res,
            status="failed",
            summary=f"INVALID_NUMERIC_DATA: {payment_info['parse_error']}",
            data={"invoice_id": inv_row["invoice_id"], "error_code": "INVALID_NUMERIC_DATA"},
            validation_messages=validation_messages + [payment_info["parse_error"]],
            evidence=evidence,
            approval_required=False,
            error_code="INVALID_NUMERIC_DATA",
        )

    for pid in payment_info["payment_ids"]:
        evidence.append(
            CitationEvidence(
                document_id=pid,
                document_title="Payment Ledger Record",
                chunk_id=f"{pid}-PAY",
                page_number=1,
                citation_text=(
                    f"Payment {pid} for {inv_row['invoice_id']}: "
                    f"status={payment_info['payment_status']}, "
                    f"paid_amount={payment_info['paid_amount']:,.2f}, "
                    f"pending_amount={payment_info['pending_payment_amount']:,.2f}"
                ),
                relevance_score=1.0,
            )
        )

    if payment_info["duplicate_payments"] or payment_info["already_paid_blocked"]:
        block_reasons.extend(payment_info["messages"])
    elif payment_info["messages"]:
        review_reasons.extend(payment_info["messages"])

    # 2. Check Purchase Order & PO Approver
    po_row = pos_by_id.get(po_id) if po_id else None
    if po_row is None:
        missing_records.append(f"purchase_order:{po_id or 'MISSING'}")
        review_reasons.append(
            f"Linked Purchase Order '{po_id or 'N/A'}' not found in purchase_orders.csv."
        )
        hard_blocked = bool(block_reasons)
        early_status = "blocked" if hard_blocked else "needs_review"
        early_code = (
            "ALREADY_PAID"
            if payment_info["already_paid_blocked"]
            else "DUPLICATE_INVOICE"
            if duplicate_invoices
            else "DUPLICATE_PAYMENT"
            if payment_info["duplicate_payments"]
            else gate_error_code
            if (gate_error_code is not None and not using_override) or (gate_error_code == "INVALID_PO_MAPPING")
            else "PO_NOT_FOUND"
        )
        result = ReconciliationResult(
            invoice_id=inv_row["invoice_id"],
            po_id=po_id or None,
            supplier_id=inv_supplier_id or None,
            invoice_amount=invoice_amount,
            currency=inv_currency,
            invoice_status=inv_status,
            document_id=document_id,
            document_needs_review=document_needs_review,
            extracted_confidence=extracted_confidence,
            confidence_threshold_used=CONFIDENCE_REVIEW_THRESHOLD,
            payment_status=payment_info["payment_status"],
            paid_amount=payment_info["paid_amount"],
            pending_payment_amount=payment_info["pending_payment_amount"],
            payment_ids=payment_info["payment_ids"],
            duplicate_payments=payment_info["duplicate_payments"],
            duplicate_invoices=duplicate_invoices,
            duplicate_request_detected=duplicate_request_detected,
            matched_identifiers={"invoice_id": inv_row["invoice_id"]},
            missing_records=missing_records,
            review_status="blocked" if hard_blocked else "needs_review",
            review_reasons=block_reasons + review_reasons,
            auth_verified=auth_verified,
            auth_state=auth_res.auth_state,
            approved_review_id=approved_review_id,
            approved_review_version=approved_review_version,
            approved_reviewer_id=approved_reviewer_id,
        )
        return _finalize_invoice_response(
            correlation_id=correlation_id,
            params=params,
            auth_res=auth_res,
            status=early_status,
            summary=(
                f"{early_code}: Invoice '{inv_row['invoice_id']}' references missing PO '{po_id or 'N/A'}'."
            ),
            data=result.model_dump(mode="json"),
            validation_messages=validation_messages + block_reasons + review_reasons,
            evidence=evidence,
            approval_required=True,
            error_code=early_code,
        )

    po_supplier_id = po_row.get("supplier_id", "").strip().upper()
    raw_po_status = po_row.get("status")
    po_status = (
        raw_po_status.strip()
        if isinstance(raw_po_status, str)
        else str(raw_po_status or "").strip()
    )
    normalized_po_status = normalize_text(po_status)
    po_approved_by = (po_row.get("approved_by") or "").strip()
    po_approval_verified: Optional[bool] = None
    po_unknown_status = False

    evidence.append(
        CitationEvidence(
            document_id=po_row["po_id"],
            document_title="Purchase Order Record",
            chunk_id=f"{po_row['po_id']}-PO",
            page_number=1,
            citation_text=(
                f"PO {po_row['po_id']}: supplier_id={po_supplier_id}, "
                f"status={po_status or 'BLANK'}, approved_by={po_approved_by or 'NONE'}"
            ),
            relevance_score=1.0,
        )
    )

    if normalized_po_status in _APPROVED_PO_STATUSES:
        matched_fields.append("po_status")
        if not po_approved_by:
            po_approval_verified = False
            review_reasons.append(
                f"Purchase Order {po_id} (status='{po_status}') is missing 'approved_by'."
            )
        else:
            approver_profile = lookup_employee_profile(po_approved_by)
            if approver_profile is None or not approver_profile["active"]:
                po_approval_verified = False
                review_reasons.append(
                    f"Purchase Order {po_id} approver '{po_approved_by}' is missing or inactive in employees.csv."
                )
            elif approver_profile["role"] not in {"manager", "approver"}:
                po_approval_verified = False
                review_reasons.append(
                    f"Purchase Order {po_id} approver '{po_approved_by}' holds non-manager role "
                    f"'{approver_profile['role']}' in employees.csv."
                )
            else:
                po_approval_verified = True
                matched_fields.append("po_approver")
    elif normalized_po_status in _KNOWN_NON_APPROVED_PO_STATUSES:
        po_approval_verified = False
        review_reasons.append(
            f"Purchase Order {po_id} has non-approved status '{po_status}' "
            f"(must be 'approved' or 'received')."
        )
    else:
        po_approval_verified = False
        po_unknown_status = True
        if not normalized_po_status:
            review_reasons.append(
                f"Purchase Order {po_id} has blank or missing status "
                f"(allowed approved statuses: 'approved', 'received')."
            )
        else:
            review_reasons.append(
                f"Purchase Order {po_id} has unknown or malformed status '{po_status}' "
                f"(allowed approved statuses: 'approved', 'received')."
            )

    # Supplier identity & active directory check
    supplier_lookup_id = po_supplier_id or inv_supplier_id
    supplier_row = suppliers_by_id.get(supplier_lookup_id) if supplier_lookup_id else None
    supplier_name = supplier_row.get("supplier_name") if supplier_row else None
    supplier_active = (
        normalize_text(supplier_row.get("active")) == "true"
        if supplier_row is not None
        else None
    )

    supplier_mismatch = False
    if not inv_supplier_id:
        supplier_mismatch = True
        review_reasons.append(
            f"Invoice '{inv_row['invoice_id']}' is missing supplier_id (PO {po_id} specifies '{po_supplier_id}')."
        )
    elif po_supplier_id and inv_supplier_id != po_supplier_id:
        supplier_mismatch = True
        review_reasons.append(
            f"Supplier mismatch: invoice lists '{inv_supplier_id}' while PO {po_id} lists '{po_supplier_id}'."
        )
    elif inv_supplier_id and po_supplier_id:
        matched_fields.append("supplier_id")

    if supplier_row is None:
        missing_records.append(f"supplier:{supplier_lookup_id or 'MISSING'}")
        review_reasons.append(f"Supplier '{supplier_lookup_id}' not found in suppliers.csv.")
    elif supplier_active is False:
        review_reasons.append(f"Supplier '{supplier_lookup_id}' is marked inactive.")

    # Currency check
    currency_mismatch = inv_currency != _EXPECTED_DATASET_CURRENCY
    if currency_mismatch:
        review_reasons.append(
            f"Currency mismatch: invoice is in '{inv_currency}', expected '{_EXPECTED_DATASET_CURRENCY}'."
        )
    else:
        matched_fields.append("currency")

    # 3. PO lines & Goods Receipts 3-way matching (deduplicating duplicate receipt_id rows)
    po_lines = po_lines_by_po.get(po_id, [])
    if not po_lines:
        missing_records.append(f"purchase_order_lines:{po_id}")
        review_reasons.append(f"No line items found for PO '{po_id}' in purchase_order_lines.csv.")

    po_grs = grs_by_po.get(po_id, [])
    if po_lines and not po_grs:
        missing_records.append(f"goods_receipts:{po_id}")

    gr_qty_by_sku: dict[str, int] = defaultdict(int)
    gr_ids_by_sku: dict[str, list[str]] = defaultdict(list)
    seen_receipt_sku: set[tuple[str, str]] = set()
    duplicate_receipt_ids_by_sku: dict[str, list[str]] = defaultdict(list)
    duplicate_receipts: list[str] = []

    for gr in po_grs:
        rec_id = (gr.get("receipt_id") or "").strip()
        sku = (gr.get("sku") or "").strip().upper()
        rec_qty_f, rec_err = parse_finite_float(
            gr.get("received_quantity"),
            field_name=f"goods_receipts[{rec_id or po_id}].received_quantity",
            min_value=0.0,
        )
        if rec_err is not None or rec_qty_f is None or not rec_qty_f.is_integer():
            return _finalize_invoice_response(
                correlation_id=correlation_id,
                params=params,
                auth_res=auth_res,
                status="failed",
                summary=f"INVALID_NUMERIC_DATA: Invalid received_quantity on goods receipt '{rec_id}'.",
                data={"invoice_id": inv_row["invoice_id"], "error_code": "INVALID_NUMERIC_DATA"},
                validation_messages=validation_messages + [rec_err or f"Non-integer received_quantity on '{rec_id}'."],
                evidence=evidence,
                approval_required=False,
                error_code="INVALID_NUMERIC_DATA",
            )
        rec_qty_int = int(rec_qty_f)
        if rec_id:
            dedup_key = (rec_id.upper(), sku)
            if dedup_key in seen_receipt_sku:
                duplicate_receipts.append(rec_id)
                duplicate_receipt_ids_by_sku[sku].append(rec_id)
                continue
            seen_receipt_sku.add(dedup_key)
        gr_qty_by_sku[sku] += rec_qty_int
        if rec_id:
            gr_ids_by_sku[sku].append(rec_id)

    duplicate_receipts = sorted(set(duplicate_receipts))
    if duplicate_receipts:
        review_reasons.append(
            f"Duplicate goods receipt record(s) for PO {po_id} were deduplicated cleanly: "
            f"{duplicate_receipts}."
        )

    # Aggregate caller invoice lines by SKU and detect duplicates/price conflicts
    inv_lines_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    duplicate_invoice_lines: list[str] = []
    for li in inv_row.get("line_items", []):
        sku_norm = li["sku"].strip().upper()
        inv_lines_by_sku[sku_norm].append(li)
    for sku_norm, entries in inv_lines_by_sku.items():
        if len(entries) > 1:
            duplicate_invoice_lines.append(sku_norm)
    duplicate_invoice_lines = sorted(duplicate_invoice_lines)
    if duplicate_invoice_lines:
        review_reasons.append(
            f"Invoice contains duplicate line item entries for SKU(s): {duplicate_invoice_lines}."
        )

    po_total = 0.0
    received_value = 0.0
    line_variances: list[LineVariance] = []
    missing_goods_receipts: list[str] = []
    unit_price_variances: list[str] = []
    po_skus: set[str] = set()

    def _po_line_sort_key(row: dict[str, str]) -> int:
        val, _ = parse_finite_float(row.get("line_number"), field_name="line_number", min_value=0.0)
        return int(val) if val is not None else 0

    for line in sorted(po_lines, key=_po_line_sort_key):
        sku = (line.get("sku") or "").strip().upper()
        po_skus.add(sku)
        qty_f, qty_err = parse_finite_float(
            line.get("quantity"), field_name=f"purchase_order_lines[{sku}].quantity", min_value=0.0
        )
        price_f, price_err = parse_finite_float(
            line.get("unit_price"), field_name=f"purchase_order_lines[{sku}].unit_price", min_value=0.0
        )
        line_num_f, _ = parse_finite_float(line.get("line_number"), field_name="line_number", min_value=0.0)
        if qty_err is not None or price_err is not None or qty_f is None or price_f is None:
            return _finalize_invoice_response(
                correlation_id=correlation_id,
                params=params,
                auth_res=auth_res,
                status="failed",
                summary=f"INVALID_NUMERIC_DATA: Corrupt quantity/unit_price on PO {po_id} line '{sku}'.",
                data={"invoice_id": inv_row["invoice_id"], "error_code": "INVALID_NUMERIC_DATA"},
                validation_messages=validation_messages + [qty_err or price_err or "Invalid PO line numbers."],
                evidence=evidence,
                approval_required=False,
                error_code="INVALID_NUMERIC_DATA",
            )

        qty = int(qty_f)
        unit_price = float(price_f)
        line_total = round(qty * unit_price, 2)
        po_total += line_total

        rec_qty = gr_qty_by_sku.get(sku, 0)
        rec_ids = gr_ids_by_sku.get(sku, [])
        dup_rec_ids = sorted(set(duplicate_receipt_ids_by_sku.get(sku, [])))
        receipt_found = bool(rec_ids)
        received_value += round(rec_qty * unit_price, 2)
        qty_var = rec_qty - qty

        if not receipt_found:
            missing_goods_receipts.append(sku)
            review_reasons.append(
                f"Missing goods receipt for ordered SKU '{sku}' (ordered qty={qty})."
            )
        elif qty_var != 0:
            review_reasons.append(
                f"Quantity variance on SKU '{sku}': ordered {qty}, received {rec_qty} (variance={qty_var:+d})."
            )

        inv_sku_entries = inv_lines_by_sku.get(sku, [])
        inv_li_qty: Optional[int] = None
        inv_li_price: Optional[float] = None
        unit_price_var: Optional[float] = None
        inv_qty_var: Optional[int] = None
        line_amt_var: Optional[float] = None

        if inv_sku_entries:
            inv_li_qty = sum(int(entry["quantity"]) for entry in inv_sku_entries)
            distinct_prices = {float(entry["unit_price"]) for entry in inv_sku_entries}
            if len(distinct_prices) > 1:
                review_reasons.append(
                    f"Conflicting unit prices on duplicate invoice lines for SKU '{sku}': "
                    f"{sorted(distinct_prices)}."
                )
            invoiced_sub = sum(int(e["quantity"]) * float(e["unit_price"]) for e in inv_sku_entries)
            inv_li_price = round(invoiced_sub / inv_li_qty, 4) if inv_li_qty > 0 else float(inv_sku_entries[0]["unit_price"])
            unit_price_var = round(inv_li_price - unit_price, 4)
            inv_qty_var = inv_li_qty - qty
            line_amt_var = round(invoiced_sub - line_total, 2)

            if unit_price_var != 0.0:
                unit_price_variances.append(sku)
                review_reasons.append(
                    f"Unit price variance on SKU '{sku}': PO {unit_price:,.2f} vs "
                    f"invoice {inv_li_price:,.2f} (diff={unit_price_var:+,.4f})."
                )
            if inv_li_qty != qty:
                review_reasons.append(
                    f"Invoiced quantity differs from PO on SKU '{sku}': ordered {qty}, invoiced {inv_li_qty}."
                )
            elif receipt_found and inv_li_qty > rec_qty:
                review_reasons.append(
                    f"Invoiced quantity ({inv_li_qty}) exceeds received goods receipt quantity ({rec_qty}) on SKU '{sku}'."
                )
            if line_amt_var is not None and abs(line_amt_var) > params.amount_tolerance:
                review_reasons.append(
                    f"Invoice line amount variance on SKU '{sku}': {line_amt_var:+,.2f} {inv_currency}."
                )

        prod = products_by_sku.get(sku)
        line_variances.append(
            LineVariance(
                sku=sku,
                product_name=prod.get("product_name") if prod else None,
                line_number=int(line_num_f) if line_num_f is not None else None,
                po_quantity=qty,
                po_unit_price=unit_price,
                po_line_total=line_total,
                received_quantity=rec_qty,
                receipt_ids=rec_ids,
                receipt_found=receipt_found,
                quantity_variance=qty_var,
                invoiced_quantity=inv_li_qty,
                invoiced_unit_price=inv_li_price,
                unit_price_variance=unit_price_var,
                invoice_quantity_variance=inv_qty_var,
                line_amount_variance=line_amt_var,
                duplicate_receipt_ids=dup_rec_ids,
            )
        )

    # Check unexpected invoice SKUs not belonging to PO lines
    unexpected_invoice_skus = sorted(sku for sku in inv_lines_by_sku if sku not in po_skus)
    for extra_sku in unexpected_invoice_skus:
        entries = inv_lines_by_sku[extra_sku]
        inv_qty = sum(int(e["quantity"]) for e in entries)
        sub_total = round(sum(int(e["quantity"]) * float(e["unit_price"]) for e in entries), 2)
        eff_price = round(sub_total / inv_qty, 4) if inv_qty > 0 else float(entries[0]["unit_price"])
        prod = products_by_sku.get(extra_sku)
        line_variances.append(
            LineVariance(
                sku=extra_sku,
                product_name=prod.get("product_name") if prod else None,
                po_quantity=0,
                po_unit_price=0.0,
                po_line_total=0.0,
                received_quantity=gr_qty_by_sku.get(extra_sku, 0),
                receipt_ids=gr_ids_by_sku.get(extra_sku, []),
                receipt_found=bool(gr_ids_by_sku.get(extra_sku)),
                quantity_variance=gr_qty_by_sku.get(extra_sku, 0),
                invoiced_quantity=inv_qty,
                invoiced_unit_price=eff_price,
                unit_price_variance=eff_price,
                invoice_quantity_variance=inv_qty,
                line_amount_variance=sub_total,
                unexpected_invoice_line=True,
            )
        )
        review_reasons.append(
            f"Unexpected invoice SKU '{extra_sku}' (qty={inv_qty}, amount={sub_total:,.2f} {inv_currency}) "
            f"not present on PO {po_id}."
        )

    # Internal consistency check: caller-supplied invoice line_items sum vs header invoice_amount
    if inv_row.get("line_items"):
        inv_lines_sum = round(
            sum(int(li["quantity"]) * float(li["unit_price"]) for li in inv_row["line_items"]),
            2,
        )
        header_diff = round(invoice_amount - inv_lines_sum, 2)
        if abs(header_diff) > params.amount_tolerance:
            review_reasons.append(
                f"Invoice header amount ({invoice_amount:,.2f}) disagrees with sum of invoice "
                f"line items ({inv_lines_sum:,.2f}, diff={header_diff:+,.2f})."
            )

    po_total_opt: Optional[float] = round(po_total, 2) if po_lines else None
    received_value_opt: Optional[float] = round(received_value, 2) if po_lines else None

    unexpected_receipts = sorted(sku for sku in gr_qty_by_sku if sku not in po_skus)
    if unexpected_receipts:
        review_reasons.append(
            f"Unexpected goods receipt SKU(s) not on PO {po_id}: {', '.join(unexpected_receipts)}."
        )

    if po_grs:
        evidence.append(
            CitationEvidence(
                document_id=f"GR-{po_id}",
                document_title="Goods Receipt Records",
                chunk_id=f"{po_id}-GRS",
                page_number=1,
                citation_text="; ".join(
                    f"{g.get('receipt_id', '')}: {g.get('sku', '')} qty={g.get('received_quantity', '')} ({g.get('received_date', '')})"
                    for g in po_grs
                ),
                relevance_score=1.0,
            )
        )
        if (
            not missing_goods_receipts
            and all(lv.quantity_variance == 0 for lv in line_variances if not lv.unexpected_invoice_line)
            and not duplicate_receipts
        ):
            matched_fields.append("goods_receipt_quantities")

    # 4. Header amount variance evaluation
    amount_variance: Optional[float] = None
    if po_total_opt is not None:
        amount_variance = round(invoice_amount - po_total_opt, 2)
        if abs(amount_variance) > params.amount_tolerance:
            review_reasons.append(
                f"Amount variance: invoice {invoice_amount:,.2f} {inv_currency} vs "
                f"PO total {po_total_opt:,.2f} {_EXPECTED_DATASET_CURRENCY} "
                f"(diff={amount_variance:+,.2f})."
            )
        else:
            matched_fields.append("invoice_vs_po_total")

    # 5. Document review metadata & confidence gate (threshold 0.80 grounded in documents.csv)
    low_confidence_extraction = False
    missing_extracted_confidence = False

    if not review_gate_satisfied:
        if document_needs_review is True:
            review_reasons.append(
                f"Linked extraction metadata {document_id or inv_row['invoice_id']} carries needs_review=True "
                f"(confidence={extracted_confidence})."
            )

        if extracted_confidence is None:
            missing_extracted_confidence = True
            low_confidence_extraction = True
            review_reasons.append(
                f"Missing extracted_confidence for invoice '{inv_row['invoice_id']}'; manual review required."
            )
        elif extracted_confidence < CONFIDENCE_REVIEW_THRESHOLD:
            low_confidence_extraction = True
            review_reasons.append(
                f"Extraction confidence {extracted_confidence:.2f} is below "
                f"{CONFIDENCE_REVIEW_THRESHOLD:.2f} threshold; manual review required."
            )

    if normalize_text(inv_status) == "discrepancy" and not review_gate_satisfied:
        review_reasons.append(
            f"Source invoice {inv_row['invoice_id']} carries status='discrepancy' in invoices.csv."
        )

    all_issues = block_reasons + review_reasons
    if all_issues:
        for pol in load_dataset_records("policies"):
            if pol["policy_id"].strip() == "POL-007":
                evidence.append(
                    CitationEvidence(
                        document_id="POL-007",
                        document_title=f"{pol['title']} ({pol['version']})",
                        chunk_id="POL-007-C01",
                        page_number=1,
                        citation_text=pol["content"],
                        relevance_score=1.0,
                    )
                )
                break

    # 6. Determine aggregate status & primary error_code
    hard_blocked = bool(block_reasons)
    if hard_blocked:
        review_status = "blocked"
        status = "blocked"
        approval_required = True
        if payment_info["already_paid_blocked"]:
            error_code: Optional[str] = "ALREADY_PAID"
        elif duplicate_invoices:
            error_code = "DUPLICATE_INVOICE"
        elif payment_info["duplicate_payments"]:
            error_code = "DUPLICATE_PAYMENT"
        else:
            error_code = "RECONCILIATION_BLOCKED"
        summary = (
            f"BLOCKED ({error_code}): Invoice '{inv_row['invoice_id']}' cannot proceed: "
            + "; ".join(block_reasons[:2])
        )
    elif review_reasons:
        review_status = "needs_review"
        status = "needs_review"
        approval_required = True
        if (not using_override and gate_error_code is not None) or (
            using_override and approved_review_id is not None and gate_error_code is not None
        ):
            error_code = gate_error_code
        elif po_unknown_status:
            error_code = "UNKNOWN_PO_STATUS"
        elif missing_goods_receipts:
            error_code = "MISSING_GOODS_RECEIPT"
        elif currency_mismatch:
            error_code = "CURRENCY_MISMATCH"
        elif supplier_mismatch:
            error_code = "SUPPLIER_MISMATCH"
        elif amount_variance is not None and abs(amount_variance) > params.amount_tolerance:
            error_code = "AMOUNT_VARIANCE"
        elif unit_price_variances:
            error_code = "UNIT_PRICE_VARIANCE"
        elif unexpected_invoice_skus:
            error_code = "UNEXPECTED_INVOICE_LINE"
        elif duplicate_receipts:
            error_code = "DUPLICATE_RECEIPT"
        elif payment_info["partially_paid"]:
            error_code = "PARTIAL_PAYMENT"
        elif low_confidence_extraction and not missing_extracted_confidence:
            error_code = "LOW_CONFIDENCE_EXTRACTION"
        elif (
            missing_extracted_confidence
            and normalize_text(inv_status) != "discrepancy"
            and normalized_po_status in _APPROVED_PO_STATUSES
        ):
            error_code = "MISSING_EXTRACTED_CONFIDENCE"
        elif gate_error_code is not None:
            error_code = gate_error_code
        else:
            error_code = "RECONCILIATION_REVIEW_REQUIRED"
        summary = (
            f"Invoice '{inv_row['invoice_id']}' requires review ({len(review_reasons)} issue(s)): "
            + "; ".join(review_reasons[:2])
        )
    else:
        review_status = "pass"
        status = "success"
        approval_required = False
        error_code = None
        summary = (
            f"Invoice '{inv_row['invoice_id']}' fully reconciled against PO '{po_id}' "
            f"and {len(seen_receipt_sku) or len(po_grs)} unique goods receipt line(s) "
            f"({invoice_amount:,.2f} {inv_currency})."
        )

    result = ReconciliationResult(
        invoice_id=inv_row["invoice_id"],
        po_id=po_id,
        supplier_id=inv_supplier_id or None,
        po_supplier_id=po_supplier_id or None,
        supplier_name=supplier_name,
        supplier_active=supplier_active,
        supplier_mismatch=supplier_mismatch,
        invoice_amount=invoice_amount,
        po_total=po_total_opt,
        received_value=received_value_opt,
        amount_variance=amount_variance,
        currency=inv_currency,
        expected_currency=_EXPECTED_DATASET_CURRENCY,
        currency_mismatch=currency_mismatch,
        invoice_status=inv_status,
        po_status=po_status,
        po_approved_by=po_approved_by or None,
        po_approval_verified=po_approval_verified,
        document_id=document_id,
        document_needs_review=document_needs_review,
        extracted_confidence=extracted_confidence,
        confidence_threshold_used=CONFIDENCE_REVIEW_THRESHOLD,
        low_confidence_extraction=low_confidence_extraction,
        payment_status=payment_info["payment_status"],
        paid_amount=payment_info["paid_amount"],
        pending_payment_amount=payment_info["pending_payment_amount"],
        payment_ids=payment_info["payment_ids"],
        duplicate_payments=payment_info["duplicate_payments"],
        duplicate_invoices=duplicate_invoices,
        duplicate_receipts=duplicate_receipts,
        duplicate_invoice_lines=duplicate_invoice_lines,
        unexpected_invoice_skus=unexpected_invoice_skus,
        unit_price_variances=unit_price_variances,
        duplicate_request_detected=duplicate_request_detected,
        matched_identifiers={
            "invoice_id": inv_row["invoice_id"],
            "po_id": po_id,
            "supplier_id": supplier_lookup_id,
            "receipt_ids": [g.get("receipt_id", "") for g in po_grs],
            "payment_ids": payment_info["payment_ids"],
            **({"contract_reference": contract_ref_evidence} if contract_ref_evidence else {}),
        },
        matched_fields=matched_fields,
        missing_records=missing_records,
        missing_goods_receipts=missing_goods_receipts,
        unexpected_receipts=unexpected_receipts,
        line_variances=line_variances,
        review_status=review_status,
        review_reasons=all_issues,
        auth_verified=auth_verified,
        auth_state=auth_res.auth_state,
        approved_review_id=approved_review_id,
        approved_review_version=approved_review_version,
        approved_reviewer_id=approved_reviewer_id,
    )

    return _finalize_invoice_response(
        correlation_id=correlation_id,
        params=params,
        auth_res=auth_res,
        status=status,
        summary=summary,
        data=result.model_dump(mode="json"),
        validation_messages=validation_messages + all_issues,
        evidence=evidence,
        approval_required=approval_required,
        error_code=error_code,
        audit_metadata={
            "invoice_id": inv_row["invoice_id"],
            "po_id": po_id,
            "review_status": review_status,
            "amount_variance": amount_variance,
            "missing_goods_receipts": missing_goods_receipts,
            "payment_status": payment_info["payment_status"],
            "duplicate_invoices": duplicate_invoices,
            "duplicate_payments": payment_info["duplicate_payments"],
            "duplicate_request_detected": duplicate_request_detected,
            "approved_review_id": approved_review_id,
            "approved_review_version": approved_review_version,
            "approved_reviewer_id": approved_reviewer_id,
        },
    )
