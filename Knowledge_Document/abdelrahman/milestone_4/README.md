# Milestone 4 — Persistent Audit, Deterministic RAG Citations & Trusted Document Review Gate

## 1. Overview
Milestone 4 (`abdelrahman/milestone_4/`) delivers durable auditability, deterministic RBAC-filtered policy/contract retrieval, and a fail-closed human document review workflow integrated with Milestone 2 invoice reconciliation:

- **M4.1** (`sqlite_audit_sink.py`): Persistent, WAL-enabled SQLite audit sink with transaction-scoped logging.
- **M4.2** (`app.py`, `orchestrator.py`): End-to-end lifecycle audit tracing with correlation/parent IDs and per-correlation sequence numbers.
- **M4.3a** (`rag_citations.py`): Deterministic BM25 retrieval over `policies.csv` and `contracts.csv` with RBAC pre-filtering and structural citation verification.
- **M4.3b** (`document_review.py`, `document_review_repository.py`): Persistent, versioned document review workflow with immutable original extractions and append-only revision history.
- **M4.3c** (`document_review.py`, `invoice_schemas.py`, `invoice_tools.py`): Trusted invoice review gate enforcing persisted human approval before downstream M2 reconciliation.

---

## 2. M4.1 — SQLite Audit Sink
Implemented in `abdelrahman/milestone_4/sqlite_audit_sink.py` (`SQLiteAuditSink`):
- **SQLite WAL mode & PRAGMAs:** Initializes with `PRAGMA journal_mode=WAL;` and `PRAGMA foreign_keys = ON;`.
- **Explicit transaction handling:** `sink.transaction()` acquires a `threading.Lock()`, opens a connection (`isolation_level=None`), executes `BEGIN IMMEDIATE`, yields the connection, commits on success, rolls back on any exception, and always closes the connection. Nested transactions on the same thread/sink are rejected.
- **Parameterized SQL:** All inserts and queries (`log_event_in_tx`, `get_trace`, `query_records`) use `?` parameter binding.
- **Sensitive metadata sanitization:** `_deep_sanitize_metadata()` and `redact()` recursively redact sensitive keys (`authorization`, `bearer`, `credential`, `document_content`, `file_content`, `password`, `secret`, `token`, etc.) and cap summaries at 1,000 characters.
- **SHA-256 input/output hashes:** `_deterministic_hash()` computes deterministic hashes (`inputs_hash`, `outputs_hash`) without storing raw sensitive payloads.
- **Persistent DB configuration:** Normalizes `db_path` via `Path(db_path).expanduser().resolve()` and rejects `":memory:"` with `AuditPersistenceError`.
- **Transaction-aware logging:** `log_event_in_tx(conn, ...)` enforces strict connection ownership (`self._active_tx_conn is conn` and matching thread ID) and requires an active transaction.

---

## 3. M4.2 — Full Audit Trace
Wired in `shared support packages/shared.agent_support.agents/app.py` and `orchestrator.py`:
- **Lifecycle events:** Persists orchestration, agent, and tool execution events (`AuditTraceEvent`) into `audit_events`.
- **Correlation & parent relationships:** Tracks `correlation_id` and `parent_event_id` across multi-step execution.
- **Per-correlation sequence numbers:** `log_event_in_tx()` atomically assigns `MAX(sequence_no) + 1` per `correlation_id` inside `BEGIN IMMEDIATE`.
- **Atomic audit persistence & fail-closed behavior:** With `fail_closed=True` (default), SQLite/I/O errors raise `AuditPersistenceError` so privileged operations do not silently succeed without an audit trail.
- **No recursive audit failures:** Audit persistence errors propagate directly without triggering secondary recursive audit writes.

---

## 4. M4.3a — RAG Citations
Implemented in `abdelrahman/milestone_4/rag_citations.py` (`RagRetrievalService`):
- **Deterministic chunks & IDs:** Builds stable chunks from `policies.csv` and `contracts.csv` with deterministic `chunk_id` (`{doc_id}-C{idx:02d}`), `page_number=1`, and `section="row"`.
- **BM25 retrieval & deterministic ranking:** Uses `BM25_K1=1.5`, `BM25_B=0.75`, monotonic normalization `_normalize_bm25()`, and deterministic tie-breaking `(-bm25_score, -source_priority, chunk_id)`.
- **RBAC pre-filtering:** Resolves caller identity via `ContextBridge` + `resolve_identity_context()` + `_effective_read_roles_for_identity()` and filters eligible chunks **before** BM25 scoring, IDF calculation, or conflict detection.
- **Structural citation check only:** `citation_ids_verified` verifies only that every returned `chunk_id` and `document_id` exists in the RBAC-filtered eligible corpus. It does **not** verify semantic support for a generated answer.
- **Heuristic conflict detection:** `_detect_conflicts()` checks for differing numeric values or permissive/restrictive polarity terms within the same authorized domain; it is heuristic, not semantic/NLI verification.

---

## 5. M4.3b — Document Review
Implemented in `abdelrahman/milestone_4/document_review.py` (`DocumentReviewService`) and `document_review_repository.py` (`DocumentReviewRepository`):
- **Immutable original extraction:** `original_extracted_json` is populated once from trusted internal M1 extraction (`run_trusted_extraction`) and protected by the SQLite trigger `trg_doc_reviews_immutable_original` (`BEFORE UPDATE OF original_extracted_json`) and omitted from `update_review_in_tx()`.
- **Editable vs protected fields:** `validate_corrections_against_schema()` allows only `EDITABLE_EXTRACTED_FIELDS` (`invoice_number`, `supplier_name`, `po_reference`, `contract_reference`, `effective_date`, `expiry_date`, `total_amount`, `currency`, `line_items`) and rejects `PROTECTED_EXTRACTED_FIELDS` and unknown keys.
- **Trusted reviewer authorization:** Requires a configured `TrustedAuthProvider` returning `AuthContext(verified=True)`, an active `employees.csv` profile matching `actor_id`, `role` in `{"manager", "approver"}`, and `department_domain` authorized for `document_type` (`_DOC_TYPE_ALLOWED_DOMAINS`).
- **State transitions & CAS:** `ALLOWED_REVIEW_TRANSITIONS` permits `pending_review -> {corrected, approved, rejected}` and `corrected -> {corrected, approved, rejected}`; `approved` and `rejected` are terminal. `update_review_in_tx()` enforces `WHERE review_id = ? AND version = ?`, raising `ReviewVersionConflictError` on mismatch.
- **Append-only revision history:** `document_review_revisions` is protected by `trg_doc_revisions_no_update` and `trg_doc_revisions_no_delete`.
- **Atomic persistence:** `create_review`, `correct_review`, and `resolve_review` execute review write + revision insert + `sink.log_event_in_tx()` inside a single `sink.transaction()`.

---

## 6. M4.3c — Invoice Review Gate
Implemented in `DocumentReviewService.get_approved_invoice_for_reconciliation()` (`document_review.py`), `ReconciliationResult` (`invoice_schemas.py`), and `reconcile_supplier_invoice()` (`invoice_tools.py`):
- **Authoritative CSV master data:** Master CSVs (`invoices.csv`, `documents.csv`, `suppliers.csv`, `purchase_orders.csv`, `purchase_order_lines.csv`, `goods_receipts.csv`, `payments.csv`, `products.csv`) remain authoritative for financial validation.
- **Persisted approval requirement:** CSV invoices with `needs_review=True`, `extracted_confidence < 0.80`, or missing confidence require a persisted approved review resolved by `documents.csv` `document_id`. Legacy CSV invoices not requiring review retain the standard path.
- **`InvoiceOverrideInput` bypass prevention:** `InvoiceOverrideInput` cannot establish approval (`needs_review=False` and high `extracted_confidence` never bypass the gate). Without a persisted approved review, reconciliation returns `needs_review` (or `blocked` for duplicate/already-paid invoices).
- **`effective_data` only:** Approved reconciliations use `ApprovedInvoiceReview.effective_data` (never `original_extracted` and never caller-supplied override values).
- **Gate & mapping checks:** Validates exact `document_id`, `invoice_id` association, `document_type == "invoice"`, `status == "approved"`, `approved_for_downstream is True`, `reviewer_verified is True`, non-empty `reviewer_id`, and `ExtractedDocumentData` schema (`ReviewGateError`). Safely maps `supplier_name` (unique active `suppliers.csv`), `po_reference` (`purchase_orders.csv`), `total_amount`, `currency` (`EGP`), and `line_items` (unique `products.csv` SKU/product name without fabricating SKUs).
- **Approval provenance:** `ReconciliationResult` and safe `audit_metadata` record `approved_review_id`, `approved_review_version`, and `approved_reviewer_id` without logging raw extracted financial values.

---

## 7. Authentication Limitation — Important
- `DocumentReviewService` and `RagRetrievalService` support an injected `TrustedAuthProvider` via `ContextBridge`.
- **No production JWT/gateway `TrustedAuthProvider` is currently wired** into `build_app()` (`shared support packages/shared.agent_support.agents/app.py`), `Orchestrator`, or the default `KnowledgeDocumentAgent` (`auth_provider=None`).
- `CallerContext` and `ChatSession.login()` / employee ID strings are **not** proof of identity.
- Default runtime behavior is **fail-closed**: review-required operations fail with `UNVERIFIED_CALLER` / `REVIEW_REQUIRED` until a trusted upstream identity provider is injected. This is not production-ready authentication.

---

## 8. Configuration
- **`SMARTERP_AUDIT_DB`:** Optional environment variable overriding the SQLite audit/review database path (resolved in `shared support packages/shared.agent_support.agents/app.py` via `resolve_audit_db_path()`). Relative paths are resolved against the repository root.
- **Default persistent DB path:** `shared support packages/data/audit_events.db` (`DEFAULT_AUDIT_DB_PATH`).
- **`:memory:` rejected:** Both `resolve_audit_db_path()` and `SQLiteAuditSink.__init__()` explicitly reject `":memory:"`.

---

## 9. Tests
Latest observed results (run with `PYTHONPATH="$PWD/shared support packages:$PWD"`):
- **M1:** `59 passed`
- **M2:** `56 passed`
- **M3:** `35 passed`
- **M4:** `110 passed` (includes M4.1, M4.2, M4.3a, M4.3b, and M4.3c tests)
- **Orchestrator (`shared support packages/tests/test_orchestrator.py`):** `31 passed`
- **Framework (`shared support packages/tests/`):** `478 passed, 4 failed`

The 4 framework failures in `shared support packages/tests/test_env_app_chat.py` are pre-existing configuration-related failures unrelated to Milestone 4:
- Missing `shared support packages/.env` (`test_shipped_env_files_are_safe_and_complete`).
- Three `LLM_API_KEY` error-message regex mismatches (`test_placeholder_key_means_not_configured`, `test_without_key_runs_rule_based`, `test_no_key_prints_how_to_fix`).

---

## 10. Known Limitations
- **Runtime `TrustedAuthProvider` wiring is pending:** `build_app()` does not wire a production JWT/gateway provider; review-required runtime paths fail closed.
- **RAG citation verification is structural, not semantic:** `citation_ids_verified` checks ID existence in the authorized corpus only.
- **Conflict detection is heuristic:** Numeric and polarity term matching on authorized chunks, not semantic/NLI verification.
- **Cross-department review existence oracle (Low):** `get_review()`, `correct_review()`, and `resolve_review()` can distinguish non-existent `review_id` (`None` / `REVIEW_NOT_FOUND`) from an existing review in an unauthorized department (`FORBIDDEN`).
- **Pre-existing framework config failures:** 4 tests in `shared support packages/tests/test_env_app_chat.py` fail in the current environment due to missing `.env` / `LLM_API_KEY` message expectations.

---

## 11. Reproduction Commands
```bash
PYTHONPATH="$PWD:$PWD/shared support packages" pytest abdelrahman/milestone_1/tests/ -q
PYTHONPATH="$PWD:$PWD/shared support packages" pytest abdelrahman/milestone_2/tests/ -q
PYTHONPATH="$PWD:$PWD/shared support packages" pytest abdelrahman/milestone_3/tests/ -q
PYTHONPATH="$PWD:$PWD/shared support packages" pytest abdelrahman/milestone_4/tests/ -q
PYTHONPATH="$PWD:$PWD/shared support packages" pytest shared support packages/tests/ -q
```
