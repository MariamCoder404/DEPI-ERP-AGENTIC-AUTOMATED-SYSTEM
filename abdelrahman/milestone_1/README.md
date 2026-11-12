# Milestone 1 — Foundation Policy, Compliance & Document Tools

## Tools Implemented

### 1. `retrieve_policy(params: RetrievePolicyInput) -> ToolStandardResponse`
- **File**: `abdelrahman/milestone_1/tools/policy_tools.py`
- **Data Sources**: `SmartERP_Synthetic_Dataset/policies.csv`, `SmartERP_Synthetic_Dataset/contracts.csv`
- **Behavior**:
  - Resolves caller identity via `AuthContext` (blocks explicitly unverified `AuthContext` with `UNVERIFIED_AUTH_CONTEXT`; marks raw `caller_roles` fallback as `auth_verified=False`).
  - Filters policies and contracts by `domain` and RBAC `access_scope` **before** ranking so unauthorized content is never exposed.
  - Scores passages deterministically by token overlap and returns up to `top_k` `CitationEvidence` entries.
  - Returns `status="failed"` with `error_code="INSUFFICIENT_EVIDENCE"` when no authorized passage matches.

### 2. `validate_policy_compliance(params: ValidatePolicyInput) -> ToolStandardResponse`
- **File**: `abdelrahman/milestone_1/tools/policy_tools.py`
- **Data Sources**: `policies.csv`, `contracts.csv`, `budgets.csv`, `leave_balances.csv`
- **Grounded Rules**:
  - `POL-001`: Purchase orders above **50,000 EGP** require verified active manager/approver authorization from `employees.csv` with matching domain/department attribution (`pending_approval`). Unknown `actor_id` fails closed (no separate admin/service-account registry exists).
  - `POL-002`: Purchases must not exceed remaining department budget in `budgets.csv` (`blocked` / `BUDGET_EXCEEDED`). Missing `department_id` returns `clarification_required` (`MISSING_BUDGET_CONTEXT`); caller-supplied `remaining_budget` never produces `"allowed"` (explicit `allow_what_if_simulation=True` runs non-authoritative `needs_review` mode only).
  - `CTR-01`: Caller-supplied `has_contract_evidence=True` is ignored. Supplier contracts are verified directly against `contracts.csv` by `supplier_id`, optional `contract_id`, and active date window (`CONTRACT_SUPPLIER_MISMATCH` / `EXPIRED_CONTRACT` reject; missing contract or `supplier_id` returns `clarification_required` and explicitly notes `mandatory_policy_confirmed=False` because `policies.csv` does not define a mandatory contract gate).
  - `CUR-01`: Non-EGP actions return `clarification_required` (`UNSUPPORTED_CURRENCY`) because no approved FX policy exists in `policies.csv`.
  - `POL-005`: Annual leave requests check `leave_balances.csv` via `employee_id` (`blocked` / `INSUFFICIENT_LEAVE_BALANCE`) and verified manager approval (`pending_approval`). Caller `available_balance` never yields `"allowed"`.
  - `POL-006`: Sales discounts above `10%` require verified active Sales Manager (`DPT-01`) approval (`pending_approval`).
  - `POL-007`: Invoices with unreviewed amount mismatches are blocked before payment (`INVOICE_MISMATCH_UNREVIEWED`). Verified Finance Manager (`DPT-04`) `mismatch_reviewed=True` is recorded as a session-level assertion (`persistence="session_assertion_not_persisted"`), not durable DB persistence.

### 3. `extract_document_data(params: ExtractDocumentInput, extractor: DocumentExtractorBackend | None = None) -> ToolStandardResponse`
- **File**: `abdelrahman/milestone_1/tools/document_tools.py`
- **Data Sources**: `documents.csv` (optional metadata lookup by `document_id`)
- **Supported `expected_doc_type`**: `"invoice"`, `"purchase_order"`, `"contract"`.
- **Behavior**:
  - Supports UTF-8 raw text and base64-encoded UTF-8 text.
  - Detects binary PDF payloads (`%PDF`) and remote-only `s3://...` references without local binaries, returning `status="needs_review"`, `error_code="OCR_PROVIDER_REQUIRED"`, and `auto_transaction_allowed=False` rather than simulating OCR on missing files.
  - Extracts typed fields, detects currency (`EGP`, `USD`, `EUR`, defaulting to `"EGP"`), records `field_confidence` and `field_provenance`, and enforces `confidence_score >= 0.80` (empirically aligned to `documents.csv` where `<= 0.79` requires review and `>= 0.81` clears) before allowing downstream automation (`auto_transaction_allowed=True`).

## Schemas (`abdelrahman/milestone_1/schemas/m1_schemas.py`)
- `AuthContext`
- `CitationEvidence`, `ConstraintEvaluation`, `ToolStandardResponse`
- `RetrievePolicyInput`, `ValidatePolicyInput`
- `ExtractDocumentInput`, `ExtractedDocumentData`

## Error Codes
- `UNVERIFIED_AUTH_CONTEXT`
- `INSUFFICIENT_EVIDENCE`
- `MISSING_ACTION_PAYLOAD`, `MISSING_POLICY_CONTEXT`, `MISSING_POLICY_RULE`
- `MISSING_AMOUNT`, `INVALID_AMOUNT`, `UNSUPPORTED_CURRENCY`
- `BUDGET_EXCEEDED`, `MISSING_BUDGET_CONTEXT`, `MISSING_CONTRACT_EVIDENCE`
- `INVALID_DISCOUNT`, `MISSING_DISCOUNT_PERCENT`
- `MISSING_LEAVE_DAYS`, `MISSING_LEAVE_BALANCE`, `INSUFFICIENT_LEAVE_BALANCE`
- `INVOICE_MISMATCH_UNREVIEWED`
- `UNSUPPORTED_DOCUMENT_TYPE`, `OCR_PROVIDER_REQUIRED`

## Running Tests

```bash
python3 -m pytest -v abdelrahman/milestone_1/tests/test_m1_tools.py
```
