"""
Milestone 1 — Unit Tests
==========================
Comprehensive ``pytest`` suite covering ``retrieve_policy``,
``validate_policy_compliance``, ``extract_document_data``, RBAC filtering,
trusted ``AuthContext`` boundaries, EGP policy grounding, confidence gating,
and audit-log integrity.

Run with:
    python3 -m pytest abdelrahman/milestone_1/tests/test_m1_tools.py -v

Owner: Abdelrahman Rizk
"""

from __future__ import annotations

import base64
import math
import textwrap
import uuid

import pytest
from pydantic import ValidationError

import abdelrahman.milestone_1.tools.policy_tools as policy_tools

from abdelrahman.milestone_1.schemas.m1_schemas import (
    AuthContext,
    CitationEvidence,
    ExtractDocumentInput,
    RetrievePolicyInput,
    ToolStandardResponse,
    ValidatePolicyInput,
)
from abdelrahman.milestone_1.tools.document_tools import extract_document_data
from abdelrahman.milestone_1.tools.policy_tools import (
    retrieve_policy,
    validate_policy_compliance,
)
from abdelrahman.milestone_1.utils.audit_logger import (
    clear_audit_records,
    get_audit_records,
    log_tool_execution,
)
from abdelrahman.milestone_1.utils.auth_helpers import (
    get_dev_unverified_caller_roles_state,
    is_dev_unverified_caller_roles_enabled,
    resolve_identity_context,
)


# =====================================================================
# Fixtures
# =====================================================================


@pytest.fixture(autouse=True)
def _clean_audit_log():
    """Ensure every test starts with a fresh audit store."""
    clear_audit_records()
    yield
    clear_audit_records()


# =====================================================================
# retrieve_policy tests
# =====================================================================


class TestRetrievePolicy:
    """Tests for ``retrieve_policy`` backed by policies.csv & contracts.csv."""

    def test_valid_query_returns_real_pol001_citations(self):
        """Querying procurement approval retrieves POL-001 with 50,000 EGP text."""
        params = RetrievePolicyInput(
            query="What is the procurement spending threshold?",
            domain="procurement",
            caller_roles=["Procurement Officer"],
        )
        result = retrieve_policy(params)

        assert isinstance(result, ToolStandardResponse)
        assert result.status == "success"
        assert len(result.evidence) >= 1
        assert result.approval_required is False
        pol_001 = next(
            (c for c in result.evidence if c.document_id == "POL-001"), None
        )
        assert pol_001 is not None
        assert "50,000 EGP" in pol_001.citation_text
        for cit in result.evidence:
            assert cit.document_id
            assert cit.citation_text
            assert 0.0 <= cit.relevance_score <= 1.0

    def test_top_k_respected(self):
        """Returned evidence must not exceed ``top_k``."""
        params = RetrievePolicyInput(
            query="procurement supplier contract payment terms",
            domain="procurement",
            caller_roles=["Admin"],
            top_k=2,
        )
        result = retrieve_policy(params)
        assert result.status == "success"
        assert len(result.evidence) <= 2

    def test_role_forbidden_returns_insufficient_evidence(self):
        """An unprivileged caller role cannot retrieve restricted policies."""
        params = RetrievePolicyInput(
            query="budget remaining department",
            domain="finance",
            caller_roles=["Intern"],
        )
        result = retrieve_policy(params)

        assert result.status == "failed"
        assert "INSUFFICIENT_EVIDENCE" in result.summary
        assert result.error_code == "INSUFFICIENT_EVIDENCE"
        assert result.data.get("error_code") == "INSUFFICIENT_EVIDENCE"
        assert result.evidence == []

    def test_employee_cannot_read_restricted_finance_or_contracts(self):
        """POL-002 (finance,manager) and contracts must not leak to plain employee."""
        res_fin = retrieve_policy(
            RetrievePolicyInput(
                query="department budget control",
                domain="finance",
                caller_roles=["employee"],
            )
        )
        assert res_fin.status == "failed"
        assert res_fin.evidence == []

        res_ctr = retrieve_policy(
            RetrievePolicyInput(
                query="supply agreement payment terms",
                domain="contracts",
                caller_roles=["employee"],
            )
        )
        assert res_ctr.status == "failed"
        assert res_ctr.evidence == []

    def test_wrong_domain_returns_no_results(self):
        """Querying a non-matching domain returns INSUFFICIENT_EVIDENCE."""
        params = RetrievePolicyInput(
            query="annual leave policy",
            domain="procurement",
            caller_roles=["HR Manager"],
        )
        result = retrieve_policy(params)
        assert result.status == "failed"
        assert result.error_code == "INSUFFICIENT_EVIDENCE"

    def test_caller_supplied_correlation_id_propagated(self):
        """If the caller supplies a ``correlation_id``, verified finance access propagates it."""
        # Phase 1 security update: POL-007 (finance,manager) is restricted and no longer
        # trusts unverified caller_roles when AuthContext is omitted.
        cid = str(uuid.uuid4())
        params = RetrievePolicyInput(
            query="invoice reconciliation mismatch",
            domain="finance",
            caller_roles=["Accounts Payable"],
            auth_context=AuthContext(
                actor_id="USR-FIN-1",
                roles=["Accounts Payable"],
                verified=True,
            ),
            correlation_id=cid,
        )
        result = retrieve_policy(params)
        assert result.correlation_id == cid
        assert result.status == "success"
        assert any(c.document_id == "POL-007" for c in result.evidence)

    def test_hr_domain_accessible_to_hr_manager(self):
        """Verified HR Manager can access HR-domain policy chunks."""
        # Phase 1 security update: POL-005 (hr,employee) is restricted and requires verified AuthContext.
        params = RetrievePolicyInput(
            query="annual leave balance approval",
            domain="hr",
            caller_roles=["HR Manager"],
            auth_context=AuthContext(
                actor_id="EMP-005",
                roles=["HR Manager"],
                verified=True,
            ),
        )
        result = retrieve_policy(params)
        assert result.status == "success"
        assert any(c.document_id == "POL-005" for c in result.evidence)
        assert any("leave" in c.citation_text.lower() for c in result.evidence)

    def test_contracts_retrieved_for_authorized_procurement_role(self):
        """Verified procurement roles can retrieve contract passages from contracts.csv."""
        # Phase 1 security update: contracts.csv records have restricted access_scope and
        # require verified AuthContext.
        params = RetrievePolicyInput(
            query="payment terms 30 days penalty",
            domain="contracts",
            caller_roles=["Procurement Officer"],
            auth_context=AuthContext(
                actor_id="EMP-020",
                roles=["Procurement Officer"],
                verified=True,
            ),
            top_k=3,
        )
        result = retrieve_policy(params)
        assert result.status == "success"
        assert len(result.evidence) == 3
        assert all(c.document_id.startswith("CTR-") for c in result.evidence)

    def test_missing_auth_context_blocks_restricted_policy_but_allows_all_scope(self):
        """Missing AuthContext only reads access_scope='all' policies and withholds restricted docs."""
        restricted = retrieve_policy(
            RetrievePolicyInput(
                query="invoice reconciliation mismatch",
                domain="finance",
                caller_roles=["Finance Manager"],
            )
        )
        assert restricted.status == "failed"
        assert restricted.error_code == "INSUFFICIENT_EVIDENCE"
        assert restricted.data["auth_state"] == "missing_auth_context"
        assert restricted.data["auth_verified"] is False

        public_all = retrieve_policy(
            RetrievePolicyInput(
                query="purchase orders above 50000 EGP manager approval",
                domain="procurement",
                caller_roles=["employee"],
            )
        )
        assert public_all.status == "success"
        assert any(c.document_id == "POL-001" for c in public_all.evidence)
        assert public_all.data["auth_state"] == "missing_auth_context"

    def test_verified_empty_roles_distinguished_from_unverified_context(self):
        """Verified AuthContext with empty roles returns MISSING_RBAC_ROLES, not UNVERIFIED_AUTH_CONTEXT."""
        empty_roles_res = retrieve_policy(
            RetrievePolicyInput(
                query="purchase orders manager approval",
                domain="procurement",
                caller_roles=["Admin"],
                auth_context=AuthContext(
                    actor_id="EMP-020",
                    roles=[],
                    verified=True,
                ),
            )
        )
        assert empty_roles_res.status == "blocked"
        assert empty_roles_res.error_code == "MISSING_RBAC_ROLES"
        assert empty_roles_res.data["auth_state"] == "verified_empty_roles"

    def test_cross_department_retrieval_isolation(self):
        """Verified HR Manager cannot read Finance or Sales restricted policies (H2)."""
        hr_auth = AuthContext(actor_id="EMP-005", roles=["HR Manager"], verified=True)
        fin_res = retrieve_policy(
            RetrievePolicyInput(
                query="invoice reconciliation mismatch budget",
                domain="finance",
                caller_roles=["HR Manager"],
                auth_context=hr_auth,
            )
        )
        assert fin_res.status == "failed"
        assert fin_res.error_code == "INSUFFICIENT_EVIDENCE"

        sales_res = retrieve_policy(
            RetrievePolicyInput(
                query="sales discounts 10 percent manager approval",
                domain="sales",
                caller_roles=["HR Manager"],
                auth_context=hr_auth,
            )
        )
        assert sales_res.status == "failed"
        assert sales_res.error_code == "INSUFFICIENT_EVIDENCE"

    def test_generic_manager_retrieval_scoped_by_employee_department(self):
        """Generic 'manager' is scoped by verified employees.csv department (H2)."""
        # Unattributed generic manager cannot read restricted finance docs
        unattributed = retrieve_policy(
            RetrievePolicyInput(
                query="invoice reconciliation mismatch",
                domain="finance",
                caller_roles=["manager"],
                auth_context=AuthContext(actor_id="EXT-MGR", roles=["manager"], verified=True),
            )
        )
        assert unattributed.status == "failed"
        assert unattributed.error_code == "INSUFFICIENT_EVIDENCE"

        # EMP-025 (DPT-01 Sales) can read sales restricted policy but not finance restricted policy
        sales_mgr = AuthContext(actor_id="EMP-025", roles=["manager"], verified=True)
        assert retrieve_policy(
            RetrievePolicyInput(
                query="sales discounts 10 percent",
                domain="sales",
                caller_roles=["manager"],
                auth_context=sales_mgr,
            )
        ).status == "success"
        assert retrieve_policy(
            RetrievePolicyInput(
                query="invoice reconciliation mismatch",
                domain="finance",
                caller_roles=["manager"],
                auth_context=sales_mgr,
            )
        ).status == "failed"

    def test_trusted_dev_compat_env_enables_unverified_read_fallback_only(self, monkeypatch):
        """SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES=1 permits restricted reads without setting auth_verified."""
        monkeypatch.setenv("SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES", "true")
        res = retrieve_policy(
            RetrievePolicyInput(
                query="invoice reconciliation mismatch",
                domain="finance",
                caller_roles=["Accounts Payable"],
            )
        )
        assert res.status == "success"
        assert res.data["auth_verified"] is False
        assert res.data["auth_state"] == "missing_auth_context"
        assert any(c.document_id == "POL-007" for c in res.evidence)

    def test_unverified_auth_context_is_blocked(self):
        """Explicitly unverified AuthContext is rejected rather than trusted."""
        params = RetrievePolicyInput(
            query="budget",
            domain="finance",
            caller_roles=["Admin"],
            auth_context=AuthContext(
                actor_id="EMP-001",
                roles=["Admin"],
                verified=False,
                auth_source="spoofed_header",
            ),
        )
        result = retrieve_policy(params)
        assert result.status == "blocked"
        assert result.error_code == "UNVERIFIED_AUTH_CONTEXT"
        assert result.evidence == []

    def test_verified_auth_context_overrides_spoofed_caller_roles(self):
        """Trusted AuthContext roles override spoofed caller_roles."""
        params = RetrievePolicyInput(
            query="department budget control",
            domain="finance",
            caller_roles=["Finance Manager"],  # spoofed escalation
            auth_context=AuthContext(
                actor_id="EMP-001",
                roles=["employee"],
                verified=True,
                auth_source="jwt_middleware",
            ),
        )
        result = retrieve_policy(params)
        assert result.status == "failed"
        assert result.error_code == "INSUFFICIENT_EVIDENCE"
        assert result.data["auth_verified"] is True

    def test_empty_or_whitespace_query_rejected_by_schema(self):
        """Empty or whitespace-only query fails Pydantic validation."""
        with pytest.raises(ValidationError):
            RetrievePolicyInput(
                query="   ",
                domain="procurement",
                caller_roles=["Admin"],
            )


# =====================================================================
# validate_policy_compliance tests
# =====================================================================


class TestValidatePolicyCompliance:
    """Tests for ``validate_policy_compliance`` using dataset policies & budgets."""

    def test_under_threshold_with_budget_and_contract_passes(self):
        """Amount <= 50,000 EGP, within department budget, with active contract -> success."""
        params = ValidatePolicyInput(
            action_payload={
                "action_type": "purchase_order",
                "amount": 5_000,
                "currency": "EGP",
                "department_id": "DPT-02",
                "period": "2026-Q4",  # remaining: 54,806.60 EGP
                "supplier_id": "SUP-001",  # active contract CTR-001
            },
            caller_roles=["Procurement Officer"],
        )
        result = validate_policy_compliance(params)

        assert result.status == "success"
        assert result.data["decision"] == "allowed"
        assert result.approval_required is False
        assert all(c.passed for c in result.constraints)
        assert any("EGP" in c.details for c in result.constraints)
        assert any(e.document_id == "POL-001" for e in result.evidence)
        assert any(e.document_id == "CTR-001" for e in result.evidence)

    def test_high_spend_above_50k_egp_requires_approval(self):
        """Amount > 50,000 EGP by non-manager -> pending_approval."""
        params = ValidatePolicyInput(
            action_payload={
                "action_type": "purchase_order",
                "amount": 60_000,
                "currency": "EGP",
                "department_id": "DPT-01",
                "period": "2026-Q1-2027",  # remaining: 180,208.04 EGP
                "supplier_id": "SUP-002",
            },
            caller_roles=["Procurement Officer"],
        )
        result = validate_policy_compliance(params)

        assert result.status == "pending_approval"
        assert result.data["decision"] == "approval_required"
        assert result.approval_required is True
        pol001 = next(c for c in result.constraints if c.rule_id == "POL-001")
        assert pol001.passed is False
        assert "EGP" in pol001.details

    def test_high_spend_with_approver_role_passes(self):
        """Verified department manager spending > 50,000 EGP within budget succeeds."""
        # Phase 1 security update: high-spend approval requires verified AuthContext
        # (EMP-025 is the DPT-01 manager in employees.csv; unverified caller_roles no longer approve).
        params = ValidatePolicyInput(
            action_payload={
                "action_type": "purchase_order",
                "amount": 75_000,
                "currency": "EGP",
                "department_id": "DPT-01",
                "period": "2026-Q1-2027",  # remaining: 180,208.04 EGP
                "supplier_id": "SUP-002",
            },
            caller_roles=["manager"],
            auth_context=AuthContext(
                actor_id="EMP-025",
                roles=["manager"],
                verified=True,
            ),
        )
        result = validate_policy_compliance(params)

        assert result.status == "success"
        assert result.approval_required is False
        assert result.data["decision"] == "allowed"

    # ── Phase 1 Security & Policy Integrity Tests ────────────────────────

    def test_auth_states_distinguished_and_unverified_cannot_approve(self, monkeypatch):
        """Distinguish unverified_auth_context, verified_empty_roles, inactive_actor, and dev compat."""
        base_po = {
            "action_type": "purchase_order",
            "amount": 75_000,
            "currency": "EGP",
            "department_id": "DPT-01",
            "period": "2026-Q1-2027",
            "supplier_id": "SUP-002",
        }

        unverified = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload=base_po,
                caller_roles=["Procurement Manager"],
                auth_context=AuthContext(actor_id="EMP-020", roles=["Procurement Manager"], verified=False),
            )
        )
        assert unverified.status == "blocked"
        assert unverified.error_code == "UNVERIFIED_AUTH_CONTEXT"
        assert unverified.data["auth_state"] == "unverified_auth_context"

        empty_roles = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload=base_po,
                caller_roles=["Procurement Manager"],
                auth_context=AuthContext(actor_id="EMP-020", roles=[], verified=True),
            )
        )
        assert empty_roles.status == "blocked"
        assert empty_roles.error_code == "MISSING_RBAC_ROLES"
        assert empty_roles.data["auth_state"] == "verified_empty_roles"

        # Unverified caller_roles must NEVER grant approval, even with dev read compat enabled
        monkeypatch.setenv("SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES", "1")
        unverified_roles = validate_policy_compliance(
            ValidatePolicyInput(action_payload=base_po, caller_roles=["Procurement Manager"])
        )
        assert unverified_roles.status == "pending_approval"
        assert unverified_roles.approval_required is True
        assert unverified_roles.data["auth_state"] == "missing_auth_context"

        # Inactive employee must be blocked fail-closed
        monkeypatch.setattr(
            policy_tools,
            "_lookup_employee_profile",
            lambda _actor_id: {
                "employee_id": "EMP-020",
                "department_id": "DPT-02",
                "department_domain": "procurement",
                "role": "manager",
                "active": False,
            },
        )
        inactive = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload=base_po,
                caller_roles=["Procurement Manager"],
                auth_context=AuthContext(actor_id="EMP-020", roles=["Procurement Manager"], verified=True),
            )
        )
        assert inactive.status == "blocked"
        assert inactive.error_code == "INACTIVE_ACTOR"

    def test_pol001_threshold_cannot_be_weakened_and_boundaries_exact(self):
        """Caller cannot raise POL-001 above 50,000 EGP, boundaries work, and stricter caps hold."""
        weakened = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 75_000,
                    "currency": "EGP",
                    "department_id": "DPT-01",
                    "period": "2026-Q1-2027",
                    "supplier_id": "SUP-002",
                },
                caller_roles=["employee"],
                spending_threshold_limit=1_000_000.0,
            )
        )
        assert weakened.status == "pending_approval"
        assert weakened.approval_required is True
        assert any("cannot exceed official POL-001" in m for m in weakened.validation_messages)

        at_50k = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 50_000.0,
                    "currency": "EGP",
                    "department_id": "DPT-01",
                    "period": "2026-Q1-2027",
                    "supplier_id": "SUP-002",
                },
                caller_roles=["employee"],
            )
        )
        assert at_50k.status == "success"

        above_50k = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 50_000.01,
                    "currency": "EGP",
                    "department_id": "DPT-01",
                    "period": "2026-Q1-2027",
                    "supplier_id": "SUP-002",
                },
                caller_roles=["employee"],
            )
        )
        assert above_50k.status == "pending_approval"
        assert above_50k.approval_required is True

        stricter = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 25_000.0,
                    "currency": "EGP",
                    "department_id": "DPT-01",
                    "period": "2026-Q1-2027",
                    "supplier_id": "SUP-002",
                },
                caller_roles=["employee"],
                spending_threshold_limit=20_000.0,
            )
        )
        assert stricter.status == "pending_approval"
        assert stricter.approval_required is True

    def test_self_reported_approval_and_review_flags_rejected(self):
        """Self-reported approved_by, manager_approved, and reviewed_by_finance flags are ignored."""
        po_spoof = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 75_000,
                    "currency": "EGP",
                    "department_id": "DPT-01",
                    "period": "2026-Q1-2027",
                    "supplier_id": "SUP-002",
                    "approved_by": "EMP-020",
                    "manager_approved": True,
                },
                caller_roles=["employee"],
            )
        )
        assert po_spoof.status == "pending_approval"
        assert po_spoof.approval_required is True

        disc_spoof = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "sales_discount",
                    "discount_percent": 15,
                    "manager_approved": True,
                },
                caller_roles=["employee"],
            )
        )
        assert disc_spoof.status == "pending_approval"
        assert disc_spoof.approval_required is True

        leave_spoof = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "leave_request",
                    "leave_type": "annual",
                    "employee_id": "EMP-001",
                    "days": 3,
                    "manager_approved": True,
                },
                caller_roles=["employee"],
            )
        )
        assert leave_spoof.status == "pending_approval"
        assert leave_spoof.approval_required is True

        inv_spoof = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "invoice_payment",
                    "has_amount_mismatch": True,
                    "reviewed_by_finance": True,
                },
                caller_roles=["Accounts Payable"],
            )
        )
        assert inv_spoof.status == "blocked"
        assert inv_spoof.error_code == "INVOICE_MISMATCH_UNREVIEWED"

        inv_verified = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "invoice_payment",
                    "has_amount_mismatch": True,
                    "mismatch_reviewed": True,
                },
                caller_roles=["Finance Manager"],
                auth_context=AuthContext(actor_id="EMP-010", roles=["Finance Manager"], verified=True),
            )
        )
        assert inv_verified.status == "success"

    def test_cross_department_role_isolation_and_self_approval_blocked(self):
        """Enforce department scoping (H2) and block self-approval across procurement, sales, finance, HR."""
        hr_auth = AuthContext(actor_id="EMP-005", roles=["HR Manager"], verified=True)
        generic_ext_mgr = AuthContext(actor_id="EXT-MGR", roles=["manager"], verified=True)
        sales_mgr = AuthContext(actor_id="EMP-025", roles=["Sales Manager"], verified=True)
        proc_mgr = AuthContext(actor_id="EMP-020", roles=["manager"], verified=True)

        # HR Manager cannot approve DPT-01 PO or Sales discount
        assert validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 75_000,
                    "currency": "EGP",
                    "department_id": "DPT-01",
                    "period": "2026-Q1-2027",
                    "supplier_id": "SUP-002",
                },
                caller_roles=["HR Manager"],
                auth_context=hr_auth,
            )
        ).status == "pending_approval"

        assert validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={"action_type": "sales_discount", "discount_percent": 15},
                caller_roles=["HR Manager"],
                auth_context=hr_auth,
            )
        ).status == "pending_approval"

        # Unattributed generic manager cannot approve POL-001, POL-006, or POL-007
        assert validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={"action_type": "sales_discount", "discount_percent": 15},
                caller_roles=["manager"],
                auth_context=generic_ext_mgr,
            )
        ).status == "pending_approval"
        assert validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "invoice_payment",
                    "has_amount_mismatch": True,
                    "mismatch_reviewed": True,
                },
                caller_roles=["manager"],
                auth_context=generic_ext_mgr,
            )
        ).status == "blocked"

        # Sales Manager approves sales discount
        assert validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={"action_type": "sales_discount", "discount_percent": 15},
                caller_roles=["Sales Manager"],
                auth_context=sales_mgr,
            )
        ).status == "success"

        # Sales Manager cannot approve DPT-02 PO or DPT-02 employee leave
        assert validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 51_000,
                    "currency": "EGP",
                    "department_id": "DPT-02",
                    "period": "2026-Q4",  # remaining: 54,806.60 EGP
                    "supplier_id": "SUP-002",
                },
                caller_roles=["Sales Manager"],
                auth_context=sales_mgr,
            )
        ).status == "pending_approval"
        assert validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={"action_type": "leave_request", "employee_id": "EMP-008", "days": 3},
                caller_roles=["Sales Manager"],
                auth_context=sales_mgr,
            )
        ).status == "pending_approval"

        # Procurement Manager EMP-020 can approve DPT-02 PO and DPT-02 employee leave
        assert validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 51_000,
                    "currency": "EGP",
                    "department_id": "DPT-02",
                    "period": "2026-Q4",
                    "supplier_id": "SUP-002",
                },
                caller_roles=["manager"],
                auth_context=proc_mgr,
            )
        ).status == "success"
        assert validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={"action_type": "leave_request", "employee_id": "EMP-008", "days": 3},
                caller_roles=["manager"],
                auth_context=proc_mgr,
            )
        ).status == "success"

        # Self-approval prevention across PO, Sales Discount, and HR Leave
        assert validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 51_000,
                    "currency": "EGP",
                    "department_id": "DPT-02",
                    "period": "2026-Q4",
                    "supplier_id": "SUP-002",
                    "requested_by": "EMP-020",
                },
                caller_roles=["manager"],
                auth_context=proc_mgr,
            )
        ).status == "pending_approval"
        assert validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "sales_discount",
                    "discount_percent": 15,
                    "requested_by": "EMP-025",
                },
                caller_roles=["Sales Manager"],
                auth_context=sales_mgr,
            )
        ).status == "pending_approval"
        assert validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={"action_type": "leave_request", "employee_id": "EMP-005", "days": 3},
                caller_roles=["HR Manager"],
                auth_context=hr_auth,
            )
        ).status == "pending_approval"

    def test_grounded_budget_and_leave_balance_cannot_be_spoofed_and_non_annual_leave_flagged(self):
        """Caller remaining_budget / available_balance cannot override or mask CSV lookups; sick/unpaid flagged."""
        # DPT-02 2026-Q4 has 54,806.60 EGP -> 60,000 is blocked even if caller spoofs remaining_budget=1,000,000
        budget_spoof = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 60_000,
                    "currency": "EGP",
                    "department_id": "DPT-02",
                    "period": "2026-Q4",
                    "remaining_budget": 1_000_000,
                    "has_contract_evidence": True,
                },
                caller_roles=["employee"],
            )
        )
        assert budget_spoof.status == "blocked"
        assert budget_spoof.error_code == "BUDGET_EXCEEDED"

        # Unknown department does not fall back to caller remaining_budget
        unknown_dept = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 10_000,
                    "currency": "EGP",
                    "department_id": "DPT-999",
                    "remaining_budget": 1_000_000,
                    "has_contract_evidence": True,
                },
                caller_roles=["employee"],
            )
        )
        assert unknown_dept.status == "clarification_required"
        assert unknown_dept.error_code == "MISSING_BUDGET_CONTEXT"

        # EMP-001 has 14 annual leave days -> 20 days blocked even if spoofed available_balance=99
        leave_spoof = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "leave_request",
                    "leave_type": "annual",
                    "employee_id": "EMP-001",
                    "days": 20,
                    "available_balance": 99,
                },
                caller_roles=["employee"],
            )
        )
        assert leave_spoof.status == "blocked"
        assert leave_spoof.error_code == "INSUFFICIENT_LEAVE_BALANCE"

        # Unknown employee does not fall back to caller available_balance
        unknown_emp = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "leave_request",
                    "leave_type": "annual",
                    "employee_id": "EMP-999",
                    "days": 2,
                    "available_balance": 99,
                },
                caller_roles=["employee"],
            )
        )
        assert unknown_emp.status == "clarification_required"
        assert unknown_emp.error_code == "MISSING_LEAVE_BALANCE"

        # Sick and unpaid leave return unresolved policy rule rather than inventing rules
        for lt in ("sick", "unpaid"):
            res = validate_policy_compliance(
                ValidatePolicyInput(
                    action_payload={
                        "action_type": "leave_request",
                        "leave_type": lt,
                        "employee_id": "EMP-001",
                        "days": 2,
                    },
                    caller_roles=["employee"],
                )
            )
            assert res.status == "clarification_required"
            assert res.error_code == "UNRESOLVED_LEAVE_POLICY_RULE"

    def test_non_finite_and_invalid_numeric_inputs_rejected_and_audited(self):
        """Schema and runtime reject NaN/Inf/bool/non-numeric/non-positive inputs with audited failed responses."""
        for bad_limit in (math.nan, math.inf, -math.inf):
            with pytest.raises(ValidationError):
                ValidatePolicyInput(
                    action_payload={"amount": 100},
                    caller_roles=["employee"],
                    spending_threshold_limit=bad_limit,
                )
        with pytest.raises(ValidationError):
            ValidatePolicyInput(action_payload={"amount": 100}, caller_roles=[""])
        with pytest.raises(ValidationError):
            ValidatePolicyInput(action_payload={"amount": 100}, caller_roles=["employee"], currency="   ")

        cases = [
            ({"action_type": "purchase_order", "amount": "bad"}, "INVALID_AMOUNT"),
            ({"action_type": "purchase_order", "amount": float("nan")}, "INVALID_AMOUNT"),
            ({"action_type": "purchase_order", "amount": True}, "INVALID_AMOUNT"),
            ({"action_type": "purchase_order", "amount": 100, "remaining_budget": "bad"}, "INVALID_BUDGET"),
            ({"action_type": "purchase_order", "amount": 100, "remaining_budget": float("inf")}, "INVALID_BUDGET"),
            ({"action_type": "purchase_order", "amount": 100, "remaining_budget": -5}, "INVALID_BUDGET"),
            ({"action_type": "sales_discount", "discount_percent": "ten"}, "INVALID_DISCOUNT"),
            ({"action_type": "sales_discount", "discount_percent": 120}, "INVALID_DISCOUNT"),
            ({"action_type": "sales_discount", "discount_percent": float("nan")}, "INVALID_DISCOUNT"),
            ({"action_type": "sales_discount", "discount_percent": True}, "INVALID_DISCOUNT"),
            ({"action_type": "leave_request", "days": "two"}, "INVALID_LEAVE_DAYS"),
            ({"action_type": "leave_request", "days": 0}, "INVALID_LEAVE_DAYS"),
            ({"action_type": "leave_request", "days": -2}, "INVALID_LEAVE_DAYS"),
            ({"action_type": "leave_request", "days": float("inf")}, "INVALID_LEAVE_DAYS"),
            ({"action_type": "leave_request", "days": 2, "available_balance": "bad"}, "INVALID_LEAVE_BALANCE"),
            ({"action_type": "leave_request", "days": 2, "available_balance": -1}, "INVALID_LEAVE_BALANCE"),
            ({"action_type": "leave_request", "days": 2, "available_balance": float("nan")}, "INVALID_LEAVE_BALANCE"),
            ({"action_type": "invoice_payment", "amount_variance": "bad"}, "INVALID_AMOUNT_VARIANCE"),
            ({"action_type": "invoice_payment", "amount_variance": float("nan")}, "INVALID_AMOUNT_VARIANCE"),
            ({"action_type": "invoice_payment", "amount_variance": True}, "INVALID_AMOUNT_VARIANCE"),
        ]
        for idx, (payload, expected_code) in enumerate(cases, start=1):
            clear_audit_records()
            res = validate_policy_compliance(
                ValidatePolicyInput(action_payload=payload, caller_roles=["employee"])
            )
            assert res.status == "failed", f"Case {idx} failed: {payload}"
            assert res.error_code == expected_code, f"Case {idx} code mismatch: {res.error_code}"
            records = get_audit_records()
            assert len(records) == 1
            assert records[0].status == "failed"
            assert records[0].error_code == expected_code

    def test_exceeding_department_budget_is_blocked(self):
        """POL-002: purchase exceeding remaining department budget -> blocked."""
        params = ValidatePolicyInput(
            action_payload={
                "action_type": "purchase_order",
                "amount": 60_000,
                "currency": "EGP",
                "department_id": "DPT-02",
                "period": "2026-Q4",  # remaining: 54,806.60 EGP
                "supplier_id": "SUP-001",
            },
            caller_roles=["manager"],
        )
        result = validate_policy_compliance(params)

        assert result.status == "blocked"
        assert result.data["decision"] == "blocked"
        assert result.error_code == "BUDGET_EXCEEDED"
        pol002 = next(c for c in result.constraints if c.rule_id == "POL-002")
        assert pol002.passed is False
        assert "54,806.60 EGP" in pol002.details

    def test_missing_contract_and_budget_triggers_clarification(self):
        """Missing budget or contract evidence -> clarification_required."""
        params = ValidatePolicyInput(
            action_payload={
                "action_type": "purchase_order",
                "amount": 8_000,
                "currency": "EGP",
                "remaining_budget": 20_000,
                "has_contract_evidence": False,
            },
            caller_roles=["Procurement Officer"],
        )
        result = validate_policy_compliance(params)

        assert result.status == "clarification_required"
        ctr = next(c for c in result.constraints if c.rule_id == "CTR-01")
        assert ctr.passed is False

    def test_non_egp_currency_requires_clarification_instead_of_assuming_usd(self):
        """USD action without approved FX policy returns clarification_required."""
        params = ValidatePolicyInput(
            action_payload={
                "action_type": "purchase_order",
                "amount": 10_000,
                "currency": "USD",
                "remaining_budget": 50_000,
                "has_contract_evidence": True,
            },
            caller_roles=["manager"],
        )
        result = validate_policy_compliance(params)

        assert result.status == "clarification_required"
        assert result.error_code == "UNSUPPORTED_CURRENCY"
        cur_rule = next(c for c in result.constraints if c.rule_id == "CUR-01")
        assert cur_rule.passed is False
        assert "EGP" in cur_rule.details

    def test_blocked_takes_priority_over_clarification(self):
        """Budget hard block (DPT-02 54,806.60 < 90,000) overrides missing supplier contract clarification."""
        params = ValidatePolicyInput(
            action_payload={
                "action_type": "purchase_order",
                "amount": 90_000,
                "currency": "EGP",
                "department_id": "DPT-02",
                "period": "2026-Q4",
                "has_contract_evidence": False,
            },
            caller_roles=["Procurement Officer"],
        )
        result = validate_policy_compliance(params)
        assert result.status == "blocked"
        assert result.error_code == "BUDGET_EXCEEDED"

    def test_zero_amount_purchase_passes_without_consuming_budget(self):
        """Zero-amount purchase does not fail budget or threshold checks."""
        params = ValidatePolicyInput(
            action_payload={
                "action_type": "purchase_order",
                "amount": 0,
                "currency": "EGP",
            },
            caller_roles=["Procurement Officer"],
        )
        result = validate_policy_compliance(params)
        assert result.status == "success"
        assert len(result.constraints) == 3

    def test_negative_amount_returns_failed(self):
        """Negative purchase amount produces structured failed response."""
        params = ValidatePolicyInput(
            action_payload={"action_type": "purchase_order", "amount": -500},
            caller_roles=["Procurement Officer"],
        )
        result = validate_policy_compliance(params)
        assert result.status == "failed"
        assert result.error_code == "INVALID_AMOUNT"

    def test_empty_payload_requests_clarification(self):
        """Empty action_payload returns clarification_required instead of passing."""
        params = ValidatePolicyInput(
            action_payload={},
            caller_roles=["Procurement Officer"],
        )
        result = validate_policy_compliance(params)
        assert result.status == "clarification_required"
        assert result.error_code == "MISSING_ACTION_PAYLOAD"

    def test_sales_discount_above_10_percent_requires_approval(self):
        """POL-006: discount > 10% requires sales manager approval."""
        params = ValidatePolicyInput(
            action_payload={"action_type": "sales_discount", "discount_percent": 15},
            caller_roles=["employee"],
        )
        result = validate_policy_compliance(params)
        assert result.status == "pending_approval"
        assert result.approval_required is True
        assert any(e.document_id == "POL-006" for e in result.evidence)

    def test_leave_request_exceeding_balance_is_blocked(self):
        """POL-005: leave days > employee balance in leave_balances.csv -> blocked."""
        params = ValidatePolicyInput(
            action_payload={
                "action_type": "leave_request",
                "employee_id": "EMP-001",  # annual_leave_balance = 14
                "leave_type": "annual",
                "days": 20,
            },
            caller_roles=["manager"],
        )
        result = validate_policy_compliance(params)
        assert result.status == "blocked"
        assert result.error_code == "INSUFFICIENT_LEAVE_BALANCE"

    def test_invoice_payment_with_unreviewed_mismatch_is_blocked(self):
        """POL-007: invoice with unreviewed amount mismatch is blocked before payment."""
        params = ValidatePolicyInput(
            action_payload={
                "action_type": "invoice_payment",
                "has_amount_mismatch": True,
                "amount_variance": 500.0,
            },
            caller_roles=["Accounts Payable"],
        )
        result = validate_policy_compliance(params)
        assert result.status == "blocked"
        assert result.error_code == "INVOICE_MISMATCH_UNREVIEWED"
        assert any(e.document_id == "POL-007" for e in result.evidence)


# =====================================================================
# extract_document_data tests
# =====================================================================

_CLEAN_EGP_INVOICE = textwrap.dedent("""\
    INVOICE
    Invoice Number: INV-2026-00781
    Supplier: Supplier 002
    PO Reference: PO-003
    Date: 2026-10-31

    Line Items:
    1. Steel Bolts M10  x100  EGP 250.00
    2. Safety Goggles   x50   EGP 375.00
    3. Cutting Discs    x200  EGP 480.00

    Total Amount: EGP 5,000.00
""")

_CLEAN_USD_INVOICE = textwrap.dedent("""\
    INVOICE
    Invoice Number: INV-2024-00781
    Supplier: Acme Industrial Supplies Ltd.
    PO Reference: PO-2024-4455

    Line Items:
    1. Steel Bolts M10  x100  $250.00
    2. Safety Goggles   x50   $375.00

    Total Amount: $1,105.00
""")

_INCOMPLETE_DOC = textwrap.dedent("""\
    Some unstructured text that does not
    look like a proper invoice at all.
    Reference: maybe something
""")


class TestExtractDocumentData:
    """Tests for ``extract_document_data``."""

    def test_clean_egp_invoice_high_confidence(self):
        """Well-formatted EGP invoice returns success with provenance and confidence."""
        params = ExtractDocumentInput(
            file_name="inv_003.txt",
            file_content_base64_or_text=_CLEAN_EGP_INVOICE,
            expected_doc_type="invoice",
        )
        result = extract_document_data(params)

        assert result.status == "success"
        assert result.approval_required is False
        assert result.data["confidence_score"] >= 0.85
        assert result.data["currency"] == "EGP"
        assert result.data["invoice_number"] == "INV-2026-00781"
        assert result.data["supplier_name"] == "Supplier 002"
        assert result.data["po_reference"] == "PO-003"
        assert result.data["total_amount"] == 5_000.00
        assert len(result.data["line_items"]) == 3
        assert result.data["review_status"] == "approved_for_downstream"
        assert result.data["auto_transaction_allowed"] is True
        assert "total_amount" in result.data["field_provenance"]
        assert result.data["field_confidence"]["total_amount"] > 0

    def test_explicit_dollar_symbol_detected_as_usd(self):
        """Explicit '$' symbols detect USD while preserving exact extraction."""
        params = ExtractDocumentInput(
            file_name="acme_invoice.txt",
            file_content_base64_or_text=_CLEAN_USD_INVOICE,
            expected_doc_type="invoice",
        )
        result = extract_document_data(params)

        assert result.status == "success"
        assert result.data["currency"] == "USD"
        assert result.data["supplier_name"] == "Acme Industrial Supplies Ltd"
        assert result.data["total_amount"] == 1_105.00

    def test_currency_defaults_to_egp_when_unspecified(self):
        """Currency defaults to EGP when no currency indicator appears in text."""
        params = ExtractDocumentInput(
            file_name="plain.txt",
            file_content_base64_or_text=(
                "Invoice Number: INV-9001\n"
                "Supplier: Cairo Metals\n"
                "PO Reference: PO-9001\n"
                "1. Aluminum Sheet x10 100.00\n"
                "Total Amount: 1,000.00\n"
            ),
            expected_doc_type="invoice",
        )
        result = extract_document_data(params)
        assert result.status == "success"
        assert result.data["currency"] == "EGP"

    def test_base64_encoded_utf8_text_decoded(self):
        """Base64-encoded UTF-8 document text is decoded and extracted cleanly."""
        encoded = base64.b64encode(_CLEAN_EGP_INVOICE.encode("utf-8")).decode("ascii")
        params = ExtractDocumentInput(
            file_name="encoded_inv.txt",
            file_content_base64_or_text=encoded,
            expected_doc_type="invoice",
        )
        result = extract_document_data(params)
        assert result.status == "success"
        assert result.data["invoice_number"] == "INV-2026-00781"
        assert result.data["total_amount"] == 5_000.00

    def test_binary_pdf_payload_flags_needs_review_and_blocks_auto_tx(self):
        """Binary PDF bytes require OCR backend and never trigger auto transactions."""
        pdf_b64 = base64.b64encode(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj").decode("ascii")
        params = ExtractDocumentInput(
            file_name="INV-003.pdf",
            file_content_base64_or_text=pdf_b64,
            expected_doc_type="invoice",
        )
        result = extract_document_data(params)
        assert result.status == "needs_review"
        assert result.approval_required is True
        assert result.error_code == "OCR_PROVIDER_REQUIRED"
        assert result.data["review_status"] == "unsupported_binary"
        assert result.data["auto_transaction_allowed"] is False

    def test_remote_document_id_lookup_reports_metadata_without_fake_pdf_parse(self):
        """Looking up DOC-003 from documents.csv returns metadata + needs_review."""
        params = ExtractDocumentInput(
            file_name="INV-009.pdf",
            file_content_base64_or_text="",
            expected_doc_type="invoice",
            document_id="DOC-003",
        )
        result = extract_document_data(params)
        assert result.status == "needs_review"
        assert result.approval_required is True
        assert result.data["auto_transaction_allowed"] is False
        assert result.data["storage_url"] == "s3://smarterp-demo/invoices/INV-009.pdf"
        assert len(result.evidence) == 1
        assert result.evidence[0].document_id == "DOC-003"

    def test_incomplete_doc_needs_review(self):
        """Garbled/incomplete document triggers needs_review."""
        params = ExtractDocumentInput(
            file_name="bad_scan.txt",
            file_content_base64_or_text=_INCOMPLETE_DOC,
            expected_doc_type="invoice",
        )
        result = extract_document_data(params)

        assert result.status == "needs_review"
        assert result.approval_required is True
        assert result.data["confidence_score"] < 0.85
        assert result.data["auto_transaction_allowed"] is False

    def test_partial_extraction_low_confidence(self):
        """Document with only a total triggers needs_review."""
        partial = "Total Amount: EGP 500.00"
        params = ExtractDocumentInput(
            file_name="partial.txt",
            file_content_base64_or_text=partial,
            expected_doc_type="invoice",
        )
        result = extract_document_data(params)
        assert result.status == "needs_review"
        assert result.data["total_amount"] == 500.00
        assert result.data["currency"] == "EGP"
        assert result.data["auto_transaction_allowed"] is False

    def test_unsupported_doc_type_returns_failed(self):
        """Unsupported expected_doc_type returns structured failed response."""
        params = ExtractDocumentInput(
            file_name="mystery.txt",
            file_content_base64_or_text="Some text",
            expected_doc_type="passport",
        )
        result = extract_document_data(params)
        assert result.status == "failed"
        assert result.error_code == "UNSUPPORTED_DOCUMENT_TYPE"

    def test_contract_extraction_with_pipe_items_or_dates(self):
        """Contract documents extract contract_reference, supplier, and dates."""
        contract_text = textwrap.dedent("""\
            SUPPLY AGREEMENT
            Contract ID: CTR-001
            Supplier: Supplier 001
            Effective Date: 2026-01-01
            Expiry Date: 2027-12-31
        """)
        params = ExtractDocumentInput(
            file_name="CTR-001.txt",
            file_content_base64_or_text=contract_text,
            expected_doc_type="contract",
        )
        result = extract_document_data(params)
        assert result.status == "success"
        assert result.data["contract_reference"] == "CTR-001"
        assert result.data["effective_date"] == "2026-01-01"
        assert result.data["expiry_date"] == "2027-12-31"
        assert result.data["auto_transaction_allowed"] is True

    def test_pipe_delimited_line_items_extracted(self):
        """Pipe-delimited rows are extracted as structured line items."""
        text = textwrap.dedent("""\
            Invoice Number: INV-777
            Supplier: Supplier 007
            PO Reference: PO-005
            SKU-014 | 100 | EGP 94.03
            Total Amount: EGP 9,403.00
        """)
        params = ExtractDocumentInput(
            file_name="pipe_inv.txt",
            file_content_base64_or_text=text,
            expected_doc_type="invoice",
        )
        result = extract_document_data(params)
        assert result.status == "success"
        assert len(result.data["line_items"]) == 1
        assert result.data["line_items"][0]["quantity"] == 100
        assert result.data["line_items"][0]["unit_price"] == 94.03

    def test_correlation_id_assigned_when_absent(self):
        """A correlation_id is auto-generated when not provided."""
        params = ExtractDocumentInput(
            file_name="test.txt",
            file_content_base64_or_text=_CLEAN_EGP_INVOICE,
            expected_doc_type="invoice",
        )
        result = extract_document_data(params)
        assert result.correlation_id
        uuid.UUID(result.correlation_id)


# =====================================================================
# Audit log verification
# =====================================================================


class TestAuditLogging:
    """Verify audit integrity, correlation propagation, and redaction."""

    def test_retrieve_policy_audit_entry(self):
        cid = str(uuid.uuid4())
        params = RetrievePolicyInput(
            query="procurement approval 50000",
            domain="procurement",
            caller_roles=["Admin"],
            correlation_id=cid,
        )
        retrieve_policy(params)

        records = get_audit_records(correlation_id=cid)
        assert len(records) == 1
        rec = records[0]
        assert rec.tool_name == "retrieve_policy"
        assert rec.correlation_id == cid
        assert rec.status == "success"
        assert rec.auth_verified is False
        assert rec.timestamp
        assert rec.inputs_hash
        assert rec.outputs_hash

    def test_validate_compliance_audit_entry(self):
        cid = str(uuid.uuid4())
        params = ValidatePolicyInput(
            action_payload={
                "action_type": "purchase_order",
                "amount": 2_000,
                "currency": "EGP",
                "remaining_budget": 10_000,
                "has_contract_evidence": True,
            },
            caller_roles=["Procurement Officer"],
            auth_context=AuthContext(
                actor_id="EMP-008",
                roles=["Procurement Officer"],
                verified=True,
                auth_source="jwt",
            ),
            correlation_id=cid,
        )
        validate_policy_compliance(params)

        records = get_audit_records(correlation_id=cid)
        assert len(records) == 1
        assert records[0].tool_name == "validate_policy_compliance"
        assert records[0].actor_id == "EMP-008"
        assert records[0].auth_verified is True

    def test_extract_document_audit_entry_does_not_leak_raw_text(self):
        cid = str(uuid.uuid4())
        params = ExtractDocumentInput(
            file_name="audit_test.txt",
            file_content_base64_or_text=_CLEAN_EGP_INVOICE,
            expected_doc_type="invoice",
            correlation_id=cid,
        )
        extract_document_data(params)

        records = get_audit_records(correlation_id=cid)
        assert len(records) == 1
        rec = records[0]
        assert rec.tool_name == "extract_document_data"
        assert rec.status == "success"
        assert "Steel Bolts M10" not in rec.summary
        assert "Steel Bolts M10" not in str(rec.audit_metadata)

    def test_sensitive_metadata_is_redacted(self):
        cid = str(uuid.uuid4())
        rec = log_tool_execution(
            correlation_id=cid,
            tool_name="test_tool",
            caller_roles=["Admin"],
            status="success",
            summary="ok",
            audit_metadata={"api_key": "super-secret", "safe": "value"},
        )
        assert rec.audit_metadata["api_key"] == "[REDACTED]"
        assert rec.audit_metadata["safe"] == "value"

    def test_multiple_calls_produce_separate_records(self):
        cid = str(uuid.uuid4())
        retrieve_policy(
            RetrievePolicyInput(
                query="procurement approval",
                domain="procurement",
                caller_roles=["Admin"],
                correlation_id=cid,
            )
        )
        validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 100,
                    "currency": "EGP",
                    "remaining_budget": 1000,
                    "has_contract_evidence": True,
                },
                caller_roles=["Admin"],
                correlation_id=cid,
            )
        )
        extract_document_data(
            ExtractDocumentInput(
                file_name="multi.txt",
                file_content_base64_or_text=_CLEAN_EGP_INVOICE,
                expected_doc_type="invoice",
                correlation_id=cid,
            )
        )

        records = get_audit_records(correlation_id=cid)
        assert len(records) == 3
        assert {r.tool_name for r in records} == {
            "retrieve_policy",
            "validate_policy_compliance",
            "extract_document_data",
        }

    def test_failed_retrieval_audit_entry(self):
        cid = str(uuid.uuid4())
        retrieve_policy(
            RetrievePolicyInput(
                query="budget",
                domain="finance",
                caller_roles=["Intern"],
                correlation_id=cid,
            )
        )
        records = get_audit_records(correlation_id=cid)
        assert len(records) == 1
        assert records[0].status == "failed"
        assert records[0].error_code == "INSUFFICIENT_EVIDENCE"


class TestPhase11SecurityAndContractHardening:
    """Phase 1.1 security, grounding, contract evidence, and config hardening tests."""

    def test_unknown_and_mismatched_actor_id_cannot_approve_even_with_explicit_roles(self):
        """Unknown actor_id or non-manager employee claiming privileged titles must fail closed (B1)."""
        po_payload = {
            "action_type": "purchase_order",
            "amount": 75_000,
            "currency": "EGP",
            "department_id": "DPT-01",
            "period": "2026-Q1-2027",
            "supplier_id": "SUP-002",
        }
        # Unknown actor with Finance Manager / Admin / Procurement Manager / CFO roles cannot approve PO
        for title in ("Finance Manager", "Procurement Manager", "CFO", "Admin"):
            res = validate_policy_compliance(
                ValidatePolicyInput(
                    action_payload=po_payload,
                    caller_roles=[title],
                    auth_context=AuthContext(actor_id="EXT-UNKNOWN", roles=[title], verified=True),
                )
            )
            assert res.status == "pending_approval"
            assert res.approval_required is True
            assert any("no separate admin" in m for m in res.validation_messages)

        # Empty actor_id cannot approve invoice mismatch review even as Finance Manager
        inv_unknown = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={"action_type": "invoice_payment", "has_amount_mismatch": True, "mismatch_reviewed": True},
                caller_roles=["Finance Manager"],
                auth_context=AuthContext(actor_id="", roles=["Finance Manager"], verified=True),
            )
        )
        assert inv_unknown.status == "blocked"
        assert inv_unknown.error_code == "INVOICE_MISMATCH_UNREVIEWED"

        # Active non-manager regular employee EMP-001 with spoofed Admin/Finance Manager roles cannot approve
        emp_spoof = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={"action_type": "invoice_payment", "has_amount_mismatch": True, "mismatch_reviewed": True},
                caller_roles=["Admin"],
                auth_context=AuthContext(actor_id="EMP-001", roles=["Finance Manager", "Admin"], verified=True),
            )
        )
        assert emp_spoof.status == "blocked"
        assert any("role 'employee'" in m for m in emp_spoof.validation_messages)

        # Cross-department active HR manager EMP-005 claiming Sales Manager / Finance Manager cannot approve sales or finance
        cross_sales = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={"action_type": "sales_discount", "discount_percent": 15},
                caller_roles=["Sales Manager"],
                auth_context=AuthContext(actor_id="EMP-005", roles=["Sales Manager"], verified=True),
            )
        )
        assert cross_sales.status == "pending_approval"

    def test_caller_balances_cannot_allow_actions_and_simulation_mode_is_separated(self):
        """Caller remaining_budget / available_balance never return 'allowed' without CSV IDs (B2)."""
        po_caller_budget = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 10_000,
                    "currency": "EGP",
                    "supplier_id": "SUP-002",
                    "remaining_budget": 500_000,
                },
                caller_roles=["Procurement Officer"],
            )
        )
        assert po_caller_budget.status == "clarification_required"
        assert po_caller_budget.error_code == "MISSING_BUDGET_CONTEXT"
        assert po_caller_budget.data["decision"] != "allowed"

        leave_caller_bal = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "leave_request",
                    "leave_type": "annual",
                    "days": 2,
                    "available_balance": 30,
                },
                caller_roles=["HR Manager"],
                auth_context=AuthContext(actor_id="EMP-005", roles=["HR Manager"], verified=True),
            )
        )
        assert leave_caller_bal.status == "clarification_required"
        assert leave_caller_bal.error_code == "MISSING_LEAVE_BALANCE"
        assert leave_caller_bal.data["decision"] != "allowed"

        # Explicit simulation mode is clearly separated and never produces 'allowed'
        sim = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 10_000,
                    "currency": "EGP",
                    "supplier_id": "SUP-002",
                    "remaining_budget": 100_000,
                },
                caller_roles=["Procurement Officer"],
                allow_what_if_simulation=True,
            )
        )
        assert sim.status == "needs_review"
        assert sim.data["decision"] == "what_if_simulation"
        assert sim.data["non_authoritative_simulation"] is True

        # Nonsensical leave days (> 366) rejected cleanly
        bad_days = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={"action_type": "leave_request", "leave_type": "annual", "days": 500, "employee_id": "EMP-001"},
                caller_roles=["employee"],
            )
        )
        assert bad_days.status == "failed"
        assert bad_days.error_code == "INVALID_LEAVE_DAYS"

    def test_contract_evidence_rejects_booleans_wrong_supplier_and_expired_contracts(self):
        """has_contract_evidence=True is ignored; wrong supplier and expired contracts fail cleanly (B3)."""
        # Spoofed boolean without supplier_id cannot pass CTR-01
        spoof_bool = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 5_000,
                    "currency": "EGP",
                    "department_id": "DPT-01",
                    "period": "2026-Q1-2027",
                    "has_contract_evidence": True,
                },
                caller_roles=["Procurement Officer"],
            )
        )
        assert spoof_bool.status == "clarification_required"
        assert spoof_bool.data["contract_evidence"]["mandatory_policy_confirmed"] is False
        ctr = next(c for c in spoof_bool.constraints if c.rule_id == "CTR-01")
        assert ctr.passed is False

        # Wrong supplier for contract CTR-001 (belongs to SUP-001, not SUP-002)
        wrong_sup = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 5_000,
                    "currency": "EGP",
                    "department_id": "DPT-01",
                    "period": "2026-Q1-2027",
                    "supplier_id": "SUP-002",
                    "contract_id": "CTR-001",
                },
                caller_roles=["Procurement Officer"],
            )
        )
        assert wrong_sup.status == "blocked"
        assert wrong_sup.error_code == "CONTRACT_SUPPLIER_MISMATCH"

        # Expired contract evaluated as_of=2028-06-01 (CTR-002 expires 2027-12-31)
        expired = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 5_000,
                    "currency": "EGP",
                    "department_id": "DPT-01",
                    "period": "2026-Q1-2027",
                    "supplier_id": "SUP-002",
                    "as_of": "2028-06-01",
                },
                caller_roles=["Procurement Officer"],
            )
        )
        assert expired.status == "blocked"
        assert expired.error_code == "EXPIRED_CONTRACT"

        # Malformed contract date -> INVALID_CONTRACT_DATE
        bad_date = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 5_000,
                    "currency": "EGP",
                    "department_id": "DPT-01",
                    "period": "2026-Q1-2027",
                    "supplier_id": "SUP-002",
                    "as_of": "not-a-date",
                },
                caller_roles=["Procurement Officer"],
            )
        )
        assert bad_date.status == "failed"
        assert bad_date.error_code == "INVALID_CONTRACT_DATE"

        # Unknown supplier with no contract surfaces unconfirmed policy distinction cleanly
        unknown_sup = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={
                    "action_type": "purchase_order",
                    "amount": 5_000,
                    "currency": "EGP",
                    "department_id": "DPT-01",
                    "period": "2026-Q1-2027",
                    "supplier_id": "SUP-999",
                },
                caller_roles=["Procurement Officer"],
            )
        )
        assert unknown_sup.status == "clarification_required"
        assert unknown_sup.data["contract_evidence"]["status"] == "contract_not_found"
        assert unknown_sup.data["contract_evidence"]["mandatory_policy_confirmed"] is False

    def test_pol007_session_review_assertion_audited_without_fake_persistence(self):
        """POL-007 Finance review explicitly records actor, correlation_id, and session-only nature (B4)."""
        cid = str(uuid.uuid4())
        res = validate_policy_compliance(
            ValidatePolicyInput(
                action_payload={"action_type": "invoice_payment", "has_amount_mismatch": True, "mismatch_reviewed": True},
                caller_roles=["Finance Manager"],
                auth_context=AuthContext(actor_id="EMP-010", roles=["Finance Manager"], verified=True),
                correlation_id=cid,
            )
        )
        assert res.status == "success"
        assert res.data["finance_review"]["actor_id"] == "EMP-010"
        assert res.data["finance_review"]["correlation_id"] == cid
        assert res.data["finance_review"]["persistence"] == "session_assertion_not_persisted"
        records = get_audit_records(correlation_id=cid)
        assert records[0].audit_metadata["finance_review"]["persistence"] == "session_assertion_not_persisted"

    def test_invalid_dev_env_flag_fails_closed_with_warning_and_strict_block(self, monkeypatch):
        """Unrecognized SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES fails closed and never bypasses strict mode (B6)."""
        monkeypatch.setenv("SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES", "maybe")
        enabled, warning = get_dev_unverified_caller_roles_state()
        assert enabled is False
        assert is_dev_unverified_caller_roles_enabled() is False
        assert warning and "maybe" in warning

        monkeypatch.setenv("SMARTERP_ALLOW_UNVERIFIED_CALLER_ROLES", "true")
        strict_res = resolve_identity_context(["Admin"], None, allow_unverified_fallback=False)
        assert strict_res.allowed is False
        assert strict_res.error_code == "MISSING_AUTH_CONTEXT"

    def test_extract_document_confidence_threshold_aligned_to_0_80(self):
        """Grounded extraction threshold 0.80 accepts 0.80 (PO with 4/4 or 4/5 invoice >= 0.80) vs < 0.80 (C4)."""
        # Invoice with 4 of 5 fields (weights: 0.20 + 0.20 + 0.15 + 0.25 = 0.80, no line_items 0.20)
        doc_080 = (
            "Invoice Number: INV-800\n"
            "Supplier: Supplier 002\n"
            "PO Reference: PO-003\n"
            "Total Amount: EGP 5,000.00\n"
        )
        res_080 = extract_document_data(
            ExtractDocumentInput(
                file_name="exact_080.txt",
                file_content_base64_or_text=doc_080,
                expected_doc_type="invoice",
            )
        )
        assert res_080.data["confidence_score"] == 0.80
        assert res_080.status == "success"
        assert res_080.data["auto_transaction_allowed"] is True

        # Invoice with 0.60 confidence (below 0.80) is flagged needs_review
        doc_060 = (
            "Invoice Number: INV-600\n"
            "Supplier: Supplier 002\n"
            "Total Amount: EGP 5,000.00\n"
        )
        res_060 = extract_document_data(
            ExtractDocumentInput(
                file_name="below_080.txt",
                file_content_base64_or_text=doc_060,
                expected_doc_type="invoice",
            )
        )
        assert res_060.data["confidence_score"] < 0.80
        assert res_060.status == "needs_review"
        assert res_060.data["auto_transaction_allowed"] is False
