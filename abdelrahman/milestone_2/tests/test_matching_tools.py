"""
Milestone 2 — Duplicate Detection & Record Matching Unit Tests
==============================================================
Covers ``detect_duplicates`` and ``match_records`` across SmartERP CSV
datasets and in-memory test payloads, including exact/normalized/fuzzy modes,
ambiguous tie handling, empty-field guards, invalid inputs, and audit logging.

Run with:
    python3 -m pytest abdelrahman/milestone_2/tests/test_matching_tools.py -v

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
from abdelrahman.milestone_1.utils.dataset_loader import (
    CSVDatasetRepository,
    REQUIRED_DATASET_COLUMNS,
    load_dataset_records,
)
from abdelrahman.milestone_1.utils import dataset_loader
from abdelrahman.milestone_2.schemas.matching_schemas import (
    DetectDuplicatesInput,
    MatchRecordsInput,
)
from abdelrahman.milestone_2.tools.record_matching_tools import (
    detect_duplicates,
    match_records,
)
from abdelrahman.milestone_2.tools import record_matching_tools


@pytest.fixture(autouse=True)
def _clean_audit_log():
    clear_audit_records()
    yield
    clear_audit_records()


class TestDetectDuplicates:
    """Tests for ``detect_duplicates``."""

    def test_detect_duplicates_none_on_unique_ids(self):
        """Scanning invoices on unique primary key returns zero duplicate groups."""
        params = DetectDuplicatesInput(
            dataset_name="invoices",
            match_fields=["invoice_id"],
        )
        result = detect_duplicates(params)

        assert isinstance(result, ToolStandardResponse)
        assert result.status == "success"
        assert result.data["duplicate_group_count"] == 0
        assert result.data["duplicate_groups"] == []
        assert result.data["records_mutated"] is False

    def test_detect_duplicates_real_dataset_leave_requests(self):
        """
        Real dataset leave_requests.csv has overlapping EMP-001 annual leave
        starting 2026-09-16 (LV-001-01 and LV-001-02).
        """
        params = DetectDuplicatesInput(
            dataset_name="leave_requests",
            match_fields=["employee_id", "leave_type", "start_date"],
            normalize=True,
        )
        result = detect_duplicates(params)

        assert result.status == "success"
        assert result.data["duplicate_group_count"] >= 1
        groups = result.data["duplicate_groups"]
        emp001_group = next(
            (g for g in groups if g["match_key"]["employee_id"] == "emp-001"), None
        )
        assert emp001_group is not None
        assert emp001_group["record_count"] == 2
        assert emp001_group["confidence"] == 1.0
        assert emp001_group["match_type"] == "exact"
        assert len(result.evidence) >= 1

    def test_detect_duplicates_normalized_whitespace_and_case(self):
        """Normalized mode catches case and whitespace variants non-destructively."""
        records = [
            {"supplier_id": "S1", "supplier_name": "Cairo  Metals Ltd"},
            {"supplier_id": "S2", "supplier_name": "cairo metals ltd "},
            {"supplier_id": "S3", "supplier_name": "Alexandria Paper"},
        ]
        result = detect_duplicates(
            DetectDuplicatesInput(
                dataset_name="suppliers",
                match_fields=["supplier_name"],
                normalize=True,
                records=records,
            )
        )
        assert result.status == "success"
        assert result.data["duplicate_group_count"] == 1
        grp = result.data["duplicate_groups"][0]
        assert grp["match_type"] == "normalized"
        assert grp["confidence"] == 0.9
        assert grp["record_count"] == 2
        assert "normalization" in grp["match_reason"]

    def test_detect_duplicates_exact_mode_distinguishes_case(self):
        """With normalize=False, case/whitespace variants are NOT merged."""
        records = [
            {"supplier_id": "S1", "supplier_name": "Cairo Metals"},
            {"supplier_id": "S2", "supplier_name": "cairo metals"},
        ]
        result = detect_duplicates(
            DetectDuplicatesInput(
                dataset_name="suppliers",
                match_fields=["supplier_name"],
                normalize=False,
                records=records,
            )
        )
        assert result.status == "success"
        assert result.data["duplicate_group_count"] == 0

    def test_detect_duplicates_ignores_empty_keys_by_default(self):
        """Empty approved_by cells in purchase_orders.csv are not grouped as duplicates."""
        result = detect_duplicates(
            DetectDuplicatesInput(
                dataset_name="purchase_orders",
                match_fields=["approved_by"],
            )
        )
        assert result.status == "success"
        assert result.data["skipped_empty_records"] > 0
        for grp in result.data["duplicate_groups"]:
            assert grp["match_key"]["approved_by"] != ""

    def test_detect_duplicates_invalid_dataset(self):
        """Unknown dataset returns failed with DATASET_NOT_FOUND."""
        result = detect_duplicates(
            DetectDuplicatesInput(
                dataset_name="nonexistent_table",
                match_fields=["id"],
            )
        )
        assert result.status == "failed"
        assert result.error_code == "DATASET_NOT_FOUND"

    def test_detect_duplicates_invalid_fields(self):
        """Non-existent column names return failed with INVALID_MATCH_FIELDS."""
        result = detect_duplicates(
            DetectDuplicatesInput(
                dataset_name="suppliers",
                match_fields=["nonexistent_column"],
            )
        )
        assert result.status == "failed"
        assert result.error_code == "INVALID_MATCH_FIELDS"


class TestMatchRecords:
    """Tests for ``match_records``."""

    def test_match_records_exact(self):
        """Exact match locates SUP-002 in suppliers.csv cleanly."""
        params = MatchRecordsInput(
            source_record={"supplier_name": "Supplier 002", "country": "Egypt"},
            dataset_name="suppliers",
            match_fields=["supplier_name", "country"],
            match_mode="exact",
        )
        result = match_records(params)

        assert result.status == "success"
        assert result.approval_required is False
        assert result.data["matched_count"] == 1
        assert result.data["ambiguous"] is False
        assert result.data["selected_match"]["supplier_id"] == "SUP-002"
        assert result.data["matches"][0]["match_score"] == 1.0

    def test_match_records_normalized_case_and_spaces(self):
        """Normalized match ignores casing and extra internal whitespace."""
        params = MatchRecordsInput(
            source_record={"supplier_name": "  supplier   005  "},
            dataset_name="suppliers",
            match_fields=["supplier_name"],
            match_mode="normalized",
        )
        result = match_records(params)

        assert result.status == "success"
        assert result.data["matched_count"] == 1
        assert result.data["selected_match"]["supplier_id"] == "SUP-005"

    def test_match_records_fuzzy_token_jaccard(self):
        """Fuzzy mode ranks partial token overlap and explains shared tokens."""
        candidates = [
            {"sku": "SKU-A", "product_name": "Industrial Steel Bolts M10"},
            {"sku": "SKU-B", "product_name": "Industrial Safety Goggles"},
            {"sku": "SKU-C", "product_name": "Wooden Office Desk"},
        ]
        params = MatchRecordsInput(
            source_record={"product_name": "Steel Bolts M10"},
            dataset_name="products",
            match_fields=["product_name"],
            match_mode="fuzzy",
            target_records=candidates,
        )
        result = match_records(params)

        assert result.status == "success"
        assert result.data["matched_count"] == 1
        assert result.data["matches"][0]["record"]["sku"] == "SKU-A"
        assert result.data["matches"][0]["match_score"] == 0.75
        assert "token_jaccard" in result.data["matches"][0]["match_explanation"]

    def test_match_records_ambiguous_tie_triggers_needs_review(self):
        """
        When multiple records match equally (e.g. country='Egypt' across the
        current supplier dataset), match_records marks is_ambiguous=True and
        does NOT force a match.
        """
        params = MatchRecordsInput(
            source_record={"country": "Egypt"},
            dataset_name="suppliers",
            match_fields=["country"],
            match_mode="exact",
        )
        result = match_records(params)

        assert result.status == "needs_review"
        assert result.approval_required is True
        assert result.data["ambiguous"] is True
        assert result.data["selected_match"] is None
        expected_count = sum(
            row.get("country") == "Egypt"
            for row in load_dataset_records("suppliers")
        )
        assert result.data["matched_count"] == expected_count
        assert all(m["is_ambiguous"] is True for m in result.data["matches"])

    def test_match_records_no_match_does_not_force_result(self):
        """Disjoint source record returns zero matches without forcing a winner."""
        params = MatchRecordsInput(
            source_record={"supplier_name": "Nonexistent Galactic Corp"},
            dataset_name="suppliers",
            match_fields=["supplier_name"],
            match_mode="fuzzy",
        )
        result = match_records(params)

        assert result.status == "success"
        assert result.data["match_found"] is False
        assert result.data["matched_count"] == 0
        assert result.data["selected_match"] is None

    def test_match_records_missing_source_field_returns_failed(self):
        """Empty or missing source field fails with INSUFFICIENT_MATCH_CRITERIA."""
        params = MatchRecordsInput(
            source_record={"supplier_name": ""},
            dataset_name="suppliers",
            match_fields=["supplier_name"],
        )
        result = match_records(params)
        assert result.status == "failed"
        assert result.error_code == "INSUFFICIENT_MATCH_CRITERIA"

    def test_match_records_invalid_dataset(self):
        """Unknown dataset returns DATASET_NOT_FOUND."""
        params = MatchRecordsInput(
            source_record={"name": "test"},
            dataset_name="unknown_dataset",
            match_fields=["name"],
        )
        result = match_records(params)
        assert result.status == "failed"
        assert result.error_code == "DATASET_NOT_FOUND"

    def test_match_records_invalid_fields(self):
        """Invalid match_fields returns INVALID_MATCH_FIELDS."""
        params = MatchRecordsInput(
            source_record={"bogus": "val"},
            dataset_name="suppliers",
            match_fields=["bogus"],
        )
        result = match_records(params)
        assert result.status == "failed"
        assert result.error_code == "INVALID_MATCH_FIELDS"

    def test_match_records_unverified_auth_blocked(self):
        """Explicitly unverified AuthContext is blocked."""
        params = MatchRecordsInput(
            source_record={"supplier_name": "Supplier 001"},
            dataset_name="suppliers",
            match_fields=["supplier_name"],
            auth_context=AuthContext(actor_id="EMP-001", roles=["Admin"], verified=False),
        )
        result = match_records(params)
        assert result.status == "blocked"
        assert result.error_code == "UNVERIFIED_AUTH_CONTEXT"

    def test_empty_match_fields_rejected_by_schema(self):
        """Empty match_fields rejected by Pydantic validation."""
        with pytest.raises(ValidationError):
            MatchRecordsInput(
                source_record={"supplier_name": "Supplier 001"},
                dataset_name="suppliers",
                match_fields=[],
            )

    def test_audit_logging_and_correlation_propagation(self):
        """Both detect_duplicates and match_records log audit entries with correlation_id."""
        cid = str(uuid.uuid4())
        detect_duplicates(
            DetectDuplicatesInput(
                dataset_name="invoices",
                match_fields=["invoice_id"],
                correlation_id=cid,
            )
        )
        match_records(
            MatchRecordsInput(
                source_record={"supplier_name": "Supplier 001"},
                dataset_name="suppliers",
                match_fields=["supplier_name"],
                correlation_id=cid,
            )
        )

        records = get_audit_records(correlation_id=cid)
        assert len(records) == 2
        assert {r.tool_name for r in records} == {"detect_duplicates", "match_records"}
        assert all(r.correlation_id == cid for r in records)
        assert all(r.inputs_hash and r.outputs_hash for r in records)


class TestMilestone2MatchingSecurityHardening:
    """Phase 1.1 M2 auth hardening: restricted datasets, auth_state, and dev env isolation (B5, B6)."""

    def test_unverified_caller_blocked_on_restricted_datasets_even_with_dev_env(self, monkeypatch):
        """Missing/unverified AuthContext cannot access restricted datasets even with SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES=true."""
        monkeypatch.setenv("SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES", "true")
        field_by_dataset = {
            "payroll": ["employee_id"],
            "employees": ["employee_id"],
            "budgets": ["budget_id"],
            "payments": ["payment_id"],
            "audit_events": ["event_id"],
        }
        for dataset, mfields in field_by_dataset.items():
            dup_res = detect_duplicates(
                DetectDuplicatesInput(
                    dataset_name=dataset,
                    match_fields=mfields,
                    caller_roles=["Admin", "HR Manager", "Finance Manager"],
                )
            )
            assert dup_res.status == "blocked"
            assert dup_res.error_code == "MISSING_AUTH_CONTEXT"
            assert dup_res.data["auth_state"] == "missing_auth_context"

        match_res = match_records(
            MatchRecordsInput(
                source_record={"employee_id": "EMP-001"},
                dataset_name="payroll",
                match_fields=["employee_id"],
                caller_roles=["HR Manager"],
            )
        )
        assert match_res.status == "blocked"
        assert match_res.error_code == "MISSING_AUTH_CONTEXT"
        assert match_res.data["auth_state"] == "missing_auth_context"

    def test_verified_cross_department_or_unknown_actor_forbidden_on_restricted_datasets(self):
        """Sales Manager EMP-025 and unknown actors cannot access payroll or payments."""
        sales_mgr = AuthContext(actor_id="EMP-025", roles=["Sales Manager"], verified=True)
        res_forbidden = detect_duplicates(
            DetectDuplicatesInput(
                dataset_name="payroll",
                match_fields=["employee_id"],
                caller_roles=["Sales Manager"],
                auth_context=sales_mgr,
            )
        )
        assert res_forbidden.status == "blocked"
        assert res_forbidden.error_code == "FORBIDDEN"

        unknown_admin = AuthContext(actor_id="EXT-999", roles=["HR Manager"], verified=True)
        res_unknown = match_records(
            MatchRecordsInput(
                source_record={"employee_id": "EMP-001"},
                dataset_name="employees",
                match_fields=["employee_id"],
                caller_roles=["HR Manager"],
                auth_context=unknown_admin,
            )
        )
        assert res_unknown.status == "blocked"
        assert res_unknown.error_code == "FORBIDDEN"

    def test_verified_authorized_actor_succeeds_and_distinguishes_auth_state(self):
        """Verified HR Manager accesses payroll; unverified public read reports missing_auth_context."""
        hr_mgr = AuthContext(actor_id="EMP-005", roles=["HR Manager"], verified=True)
        allowed_res = match_records(
            MatchRecordsInput(
                source_record={"employee_id": "EMP-001"},
                dataset_name="payroll",
                match_fields=["employee_id"],
                caller_roles=["HR Manager"],
                auth_context=hr_mgr,
            )
        )
        assert allowed_res.status == "success"
        assert allowed_res.data["auth_verified"] is True
        assert allowed_res.data["auth_state"] == "verified"

        unauth_public = detect_duplicates(
            DetectDuplicatesInput(dataset_name="suppliers", match_fields=["supplier_id"])
        )
        assert unauth_public.status == "success"
        assert unauth_public.data["auth_verified"] is False
        assert unauth_public.data["auth_state"] == "missing_auth_context"


@pytest.mark.parametrize("tool_name", ["detect_duplicates", "match_records"])
@pytest.mark.parametrize(
    ("csv_contents", "expected_code", "message_fragment"),
    [
        (None, "DATASET_NOT_FOUND", "Dataset file missing on disk"),
        (
            "supplier_id,country\nSUP-001,Egypt\n",
            "DATASET_SCHEMA_ERROR",
            "missing required columns",
        ),
        (
            ",".join(REQUIRED_DATASET_COLUMNS["suppliers"])
            + "\nSUP-001,Only two fields\n",
            "DATASET_FORMAT_ERROR",
            "expected 7",
        ),
    ],
    ids=["missing-file", "schema-error", "format-error"],
)
def test_matching_tools_preserve_dataset_error_classification(
    tmp_path, monkeypatch, tool_name, csv_contents, expected_code, message_fragment
):
    csv_path = tmp_path / "suppliers.csv"
    if csv_contents is not None:
        csv_path.write_text(csv_contents, encoding="utf-8")
    monkeypatch.setattr(
        dataset_loader, "_default_repo", CSVDatasetRepository(tmp_path)
    )

    if tool_name == "detect_duplicates":
        result = detect_duplicates(
            DetectDuplicatesInput(dataset_name="suppliers", match_fields=["supplier_id"])
        )
    else:
        result = match_records(
            MatchRecordsInput(
                source_record={"supplier_id": "SUP-001"},
                dataset_name="suppliers",
                match_fields=["supplier_id"],
                match_mode="exact",
            )
        )

    assert result.status == "failed"
    assert result.error_code == expected_code
    assert result.data["error_code"] == expected_code
    assert message_fragment in result.summary
    assert str(csv_path) in " ".join(result.validation_messages)


@pytest.mark.parametrize("tool_name", ["detect_duplicates", "match_records"])
def test_matching_tools_do_not_misclassify_unexpected_loader_errors(
    monkeypatch, tool_name
):
    def raise_unexpected(_dataset_name):
        raise RuntimeError("unexpected loader defect")

    monkeypatch.setattr(record_matching_tools, "load_dataset_records", raise_unexpected)
    if tool_name == "detect_duplicates":
        params = DetectDuplicatesInput(
            dataset_name="suppliers", match_fields=["supplier_id"]
        )
        invoke = detect_duplicates
    else:
        params = MatchRecordsInput(
            source_record={"supplier_id": "SUP-001"},
            dataset_name="suppliers",
            match_fields=["supplier_id"],
        )
        invoke = match_records

    with pytest.raises(RuntimeError, match="unexpected loader defect"):
        invoke(params)
