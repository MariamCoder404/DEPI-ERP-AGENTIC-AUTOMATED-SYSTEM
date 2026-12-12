# Milestone 2 — Invoice Reconciliation & Record Matching Tools

## Tools Implemented

### 1. `reconcile_supplier_invoice(params: ReconcileInvoiceInput) -> ToolStandardResponse`
- **File**: `abdelrahman/milestone_2/tools/invoice_tools.py`
- **Schemas**: `abdelrahman/milestone_2/schemas/invoice_schemas.py` (`ReconcileInvoiceInput`, `InvoiceOverrideInput`, `InvoiceLineInput`, `LineVariance`, `ReconciliationResult`)
- **Data Sources**: `invoices.csv`, `purchase_orders.csv`, `purchase_order_lines.csv`, `goods_receipts.csv`, `payments.csv`, `suppliers.csv`, `products.csv`, `documents.csv`, `employees.csv`, `policies.csv` (`POL-007`)
- **Checks Performed**:
  - Invoice existence (from `invoices.csv` or structured `invoice_data` override) plus duplicate invoice ID and duplicate invoice fingerprint detection (`DUPLICATE_INVOICE`).
  - Purchase order, PO line existence, PO status allowlist (`approved`, `received` required before approver verification; `draft`, `pending_approval`, `rejected`, blank, and unknown/malformed statuses flagged), and `approved_by` verification against active managerial profiles in `employees.csv`.
  - Supplier identity match (`invoice.supplier_id` vs `po.supplier_id`) and active status in `suppliers.csv`.
  - Currency consistency against dataset currency (`EGP`).
  - Header and line-level 3-way comparison: PO unit prices (`unit_price_variance`), unexpected invoice SKUs, duplicate invoice SKUs, invoice line-sum vs header total, missing/short/excess goods receipts, split distinct receipt aggregation, and duplicate `receipt_id` deduplication (`DUPLICATE_RECEIPT`).
  - Payment protection (`payments.csv`): blocks already-paid invoices (`ALREADY_PAID`) and duplicate payment records (`DUPLICATE_PAYMENT`), flags partial payments (`PARTIAL_PAYMENT`) and completed payments on `discrepancy` invoices, and detects repeated session reconciliation calls (`duplicate_request_detected`).
  - Source discrepancy (`invoices.csv.status == "discrepancy"`), `documents.csv.needs_review`, missing `extracted_confidence`, and extraction confidence below **0.80** (`LOW_CONFIDENCE_EXTRACTION` / `MISSING_EXTRACTED_CONFIDENCE`).
  - Zero-tolerance default (`amount_tolerance=0.0`); non-zero `amount_tolerance > 0` requires verified Finance Manager (`DPT-04`) or CFO `AuthContext`.

### 2. `detect_duplicates(params: DetectDuplicatesInput) -> ToolStandardResponse`
- **File**: `abdelrahman/milestone_2/tools/record_matching_tools.py`
- **Schemas**: `abdelrahman/milestone_2/schemas/matching_schemas.py` (`DetectDuplicatesInput`, `DuplicateGroup`)
- **Behavior**:
  - Scans any of the datasets in the repository `dataset/` directory (or caller-provided `records`) on configurable `match_fields`.
  - Supports raw exact matching (`normalize=False`) and case/whitespace-normalized matching (`normalize=True`).
  - Skips rows where all `match_fields` are empty when `ignore_empty=True` (prevents false grouping on blank optional fields such as `approved_by`).
  - Explains why each cluster matched (`match_reason`, `match_type`, deterministic match-strength indicator `1.0` exact / `0.9` normalized) and never mutates or deletes records (`records_mutated=False`).

### 3. `match_records(params: MatchRecordsInput) -> ToolStandardResponse`
- **File**: `abdelrahman/milestone_2/tools/record_matching_tools.py`
- **Schemas**: `abdelrahman/milestone_2/schemas/matching_schemas.py` (`MatchRecordsInput`, `MatchResult`)
- **Behavior**:
  - Matches a `source_record` against a target dataset or `target_records` on configurable `match_fields`.
  - Supports `exact`, `normalized`, and `fuzzy` (token Jaccard similarity) modes with per-field explanations.
  - Requires non-empty source values for `match_fields` (`INSUFFICIENT_MATCH_CRITERIA` if missing).
  - Flags tied top-scoring matches as `is_ambiguous=True` (`status="needs_review"`, `approval_required=True`, `selected_match=None`) and returns zero matches cleanly without forcing an uncertain match.

## Error Codes
- `MISSING_AUTH_CONTEXT`, `UNVERIFIED_AUTH_CONTEXT`, `MISSING_RBAC_ROLES`, `INACTIVE_ACTOR`, `FORBIDDEN`
- `INVOICE_NOT_FOUND`, `PO_NOT_FOUND`, `ALREADY_PAID`, `DUPLICATE_INVOICE`, `DUPLICATE_PAYMENT`, `PARTIAL_PAYMENT`, `DUPLICATE_RECEIPT`
- `MISSING_GOODS_RECEIPT`, `UNKNOWN_PO_STATUS`, `CURRENCY_MISMATCH`, `SUPPLIER_MISMATCH`, `AMOUNT_VARIANCE`, `UNIT_PRICE_VARIANCE`, `UNEXPECTED_INVOICE_LINE`, `LOW_CONFIDENCE_EXTRACTION`, `MISSING_EXTRACTED_CONFIDENCE`, `INVALID_NUMERIC_DATA`, `RECONCILIATION_REVIEW_REQUIRED`
- `DATASET_NOT_FOUND`, `DATASET_SCHEMA_ERROR`, `DATASET_FORMAT_ERROR`, `INVALID_MATCH_FIELDS`, `INSUFFICIENT_MATCH_CRITERIA`

## Running Tests

```bash
python3 -m pytest -v abdelrahman/milestone_2/tests/
```

## Known Ambiguities & Integration Notes
1. **Variance Tolerance**: Neither `policies.csv` nor available docs define an automatic monetary/percentage tolerance for `POL-007` ("Invoices with amount mismatches must be reviewed before payment"); therefore `amount_tolerance` defaults to `0.0` unless explicitly supplied by a caller.
2. **Dataset Discrepancy Reasons**: In `invoices.csv`, `INV-009`, `INV-015`, and `INV-027` have `status='discrepancy'` despite `invoice_amount == po_total`. `reconcile_supplier_invoice` preserves and surfaces that source discrepancy status (alongside `documents.csv.needs_review`) so matching totals alone never bypass review.
3. **Database / Orchestrator Wiring**: Tools read CSVs via `abdelrahman.milestone_1.utils.dataset_loader` and log to the in-memory `AuditLogger`; swap `DatasetRepository` and `AuditSink` during backend integration.
