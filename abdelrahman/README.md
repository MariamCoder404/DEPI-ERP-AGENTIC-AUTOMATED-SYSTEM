# Abdelrahman Rizk — SmartERP Milestones 1–4

This directory contains Abdelrahman's deterministic tools, Pydantic v2 schemas, agent integration, document review and audit components, and tests for the **DEPI SmartERP** graduation project across Milestones 1–4.

## Directory Layout

```
abdelrahman/
├── __init__.py
├── README.md
├── milestone_1/
│   ├── __init__.py
│   ├── README.md
│   ├── schemas/
│   │   ├── __init__.py
│   │   └── m1_schemas.py          # Shared SDD §6.3 response envelope, AuthContext, M1 inputs/outputs
│   ├── tools/
│   │   ├── __init__.py
│   │   ├── policy_tools.py        # retrieve_policy(), validate_policy_compliance()
│   │   └── document_tools.py      # extract_document_data() + DocumentExtractorBackend interface
│   ├── utils/
│   │   ├── __init__.py
│   │   ├── audit_logger.py        # Thread-safe in-memory AuditLogger + AuditSink protocol
│   │   ├── auth_helpers.py        # Trusted AuthContext resolution helper
│   │   └── dataset_loader.py      # Read-only CSVDatasetRepository + normalization/tokenization helpers
│   └── tests/
│       ├── __init__.py
│       └── test_m1_tools.py
└── milestone_2/
    ├── __init__.py
    ├── README.md
    ├── schemas/
    │   ├── __init__.py
    │   ├── invoice_schemas.py     # ReconcileInvoiceInput, LineVariance, ReconciliationResult
    │   └── matching_schemas.py    # DetectDuplicatesInput, DuplicateGroup, MatchRecordsInput, MatchResult
    ├── tools/
    │   ├── __init__.py
    │   ├── invoice_tools.py       # reconcile_supplier_invoice()
    │   └── record_matching_tools.py # detect_duplicates(), match_records()
    └── tests/
        ├── __init__.py
        ├── test_invoice_tools.py
        └── test_matching_tools.py
```

## Assigned Tools Summary

| Milestone | Tool | Purpose |
|---|---|---|
| Milestone 1 | `retrieve_policy()` | RBAC-filtered policy and contract passage retrieval with citations |
| Milestone 1 | `validate_policy_compliance()` | Grounded compliance evaluation (`allowed` / `approval_required` / `blocked` / `clarification_required`) |
| Milestone 1 | `extract_document_data()` | Deterministic document field extraction with confidence, provenance, and review gating |
| Milestone 2 | `reconcile_supplier_invoice()` | 3-way supplier invoice reconciliation (Invoice vs PO vs Goods Receipts, plus Payments/Documents/Employees checks) |
| Milestone 2 | `detect_duplicates()` | Non-destructive exact and normalized duplicate detection (with RBAC gating on restricted datasets) |
| Milestone 2 | `match_records()` | Exact, normalized, and fuzzy token-Jaccard record matching with ambiguity detection (with RBAC gating on restricted datasets) |

## Common Response Contract (`ToolStandardResponse`)

Every tool returns `ToolStandardResponse` (`abdelrahman/milestone_1/schemas/m1_schemas.py`):
- `status`: `"success" | "pending_approval" | "blocked" | "needs_review" | "clarification_required" | "failed"`
- `summary`: Human-readable outcome description
- `data`: Typed primary result payload (`dict`)
- `validation_messages`: Diagnostic messages, warnings, and missing-context details
- `evidence`: `list[CitationEvidence]` backing the tool result
- `constraints`: `list[ConstraintEvaluation]` evaluated during compliance checks
- `approval_required`: `bool`
- `error_code`: Optional machine-readable error code
- `correlation_id`: UUID propagated or auto-generated across tool calls and audit entries

## Running All Tests

From the repository root:

```bash
python3 -m pytest -v abdelrahman
```

## Integration Boundaries & Known Limitations

1. **Dataset and storage**: The integrated project keeps its canonical CSV data in `dataset/` (31 CSV files on current `origin/main`). The loader prefers this directory and falls back to `SmartERP_Synthetic_Dataset/` for standalone tests and fixtures. It validates required headers and row widths on each requested CSV; missing files and malformed schemas raise dataset errors. Header-only tables are accepted, including the currently empty `quotation_lines.csv` and `reservations.csv`. It never fills a missing file from another directory. M1/M2 tools read CSV data; M4 audit and review state is persisted in SQLite. There is no PostgreSQL adapter in this implementation.
2. **Shared framework imports**: M3/M4 use `shared.agent_support.agents` and `shared.hr_support.hr.core`, the framework packages present on `origin/main`. These imports require running in the integrated repository with its root on `PYTHONPATH`.
3. **Authentication Boundary & `SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES`**:
   - Missing `auth_context` resolves to `auth_state="missing_auth_context"` (`auth_verified=False`), which never satisfies privileged approvals (`validate_policy_compliance`), never authorizes Finance `amount_tolerance > 0`, and never unlocks restricted Milestone 2 datasets (`payroll`, `employees`, `leave_balances`, `budgets`, `payments`, `contracts`, `policies`, `audit_events`).
   - Passing `AuthContext(..., verified=False)` always blocks with `UNVERIFIED_AUTH_CONTEXT`; verified empty roles block with `MISSING_RBAC_ROLES`; unknown/inactive `actor_id` cannot approve privileged actions because no separate admin or service-account registry exists outside `employees.csv`.
   - `SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES` accepts only `"1"`, `"true"`, `"yes"` (truthy) or `""`, `"0"`, `"false"`, `"no"` (falsy), failing closed with a warning on unrecognized values. Even when enabled, it applies **strictly** to non-privileged `retrieve_policy` compatibility reads and never grants approvals or restricted Milestone 2 access.
4. **Audit behavior**: M1/M2's default `AuditLogger` is in-memory. M4 provides a persistent SQLite audit sink and review repository; production database deployment remains outside this implementation.
5. **Currency**: The SmartERP dataset uses **EGP** (Egyptian Pounds). Monetary rules and reconciliations enforce EGP and do not perform ungrounded FX conversions.
6. **Authentication readiness**: `CallerContext` is the shared framework's request context, not proof of identity by itself. A trusted production authentication provider is not wired into the default runtime; privileged flows fail closed without one.
