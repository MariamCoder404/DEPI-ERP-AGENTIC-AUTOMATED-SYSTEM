"""Knowledge & Documentation adapter: M1/M2 tools plus M4 deterministic RAG."""
import sys
from config.settings import ROOT_DIR, DATASET_DIR
KD_ROOT = ROOT_DIR / "Knowledge_Document"
if str(KD_ROOT) not in sys.path:
    sys.path.insert(0, str(KD_ROOT))

from abdelrahman.milestone_1.utils import dataset_loader
dataset_loader._default_repo = dataset_loader.CSVDatasetRepository(DATASET_DIR)

from abdelrahman.milestone_1.schemas.m1_schemas import (
    RetrievePolicyInput, ValidatePolicyInput, ExtractDocumentInput, AuthContext,
)
from abdelrahman.milestone_1.tools.policy_tools import retrieve_policy, validate_policy_compliance
from abdelrahman.milestone_1.tools.document_tools import extract_document_data
from abdelrahman.milestone_2.schemas.invoice_schemas import ReconcileInvoiceInput
from abdelrahman.milestone_2.schemas.matching_schemas import DetectDuplicatesInput, MatchRecordsInput
from abdelrahman.milestone_2.tools.invoice_tools import reconcile_supplier_invoice
from abdelrahman.milestone_2.tools.record_matching_tools import detect_duplicates, match_records
from abdelrahman.milestone_4.rag_citations import RagRetrievalService, RagQueryInput
from shared.hr_support.hr.core import CallerContext
from abdelrahman.milestone_1.utils.auth_helpers import lookup_employee_profile

class _DatasetAuthProvider:
    """Prototype identity provider: derives roles only from the canonical employees.csv."""
    def authenticate(self, caller, auth_evidence=None):
        profile = lookup_employee_profile(caller.user_id)
        if not profile or not profile.get("active"):
            return AuthContext(actor_id=caller.user_id, roles=[], verified=False,
                               auth_source="dataset_employee_lookup")
        roles = [profile["role"], profile["department_domain"]]
        return AuthContext(actor_id=caller.user_id, roles=roles, verified=True,
                           auth_source="dataset_employee_lookup")

_rag = RagRetrievalService(auth_provider=_DatasetAuthProvider())

def _caller(user):
    if user is None:
        return None
    profile = lookup_employee_profile(user.employee_id)
    if not profile:
        raise PermissionError("RAG requires a valid active employee record.")
    role = profile["role"]
    if role not in {"employee", "manager", "approver"}:
        raise PermissionError("The employee record has an unsupported role for RAG.")
    return CallerContext(user_id=user.employee_id, role=role,
                         department_id=profile["department_id"])

def invoke(tool: str, user=None, **args):
    if user is not None:
        args.pop("auth_context", None)
        args.pop("caller_roles", None)
    funcs = {
        "retrieve_policy": (retrieve_policy, RetrievePolicyInput),
        "validate_policy_compliance": (validate_policy_compliance, ValidatePolicyInput),
        "extract_document_data": (extract_document_data, ExtractDocumentInput),
    }
    if tool in funcs:
        fn, model = funcs[tool]
        safe_args = dict(args)

        if user is not None and tool in {
            "retrieve_policy",
            "validate_policy_compliance",
        }:
            profile = lookup_employee_profile(user.employee_id)

            if not profile or not profile.get("active"):
                raise PermissionError(
                    "Policy tools require a valid, active employee identity."
                )

            trusted_roles = [
                profile["role"],
                profile["department_domain"],
            ]

            safe_args["caller_roles"] = trusted_roles
            safe_args["auth_context"] = AuthContext(
                actor_id=user.employee_id,
                roles=trusted_roles,
                verified=True,
                auth_source="dataset_employee_lookup",
            )
            return fn(model.model_validate(safe_args)).model_dump(mode="json")
    if tool == "reconcile_supplier_invoice":
        return reconcile_supplier_invoice(ReconcileInvoiceInput.model_validate(args)).model_dump(mode="json")
    if tool == "detect_duplicates":
        return detect_duplicates(DetectDuplicatesInput.model_validate(args)).model_dump(mode="json")
    if tool == "match_records":
        return match_records(MatchRecordsInput.model_validate(args)).model_dump(mode="json")
    if tool == "rag_query":
        caller = _caller(user)
        result = _rag.query(RagQueryInput.model_validate(args), caller=caller)
        return result.model_dump(mode="json")
    raise ValueError(f"Unknown Knowledge/Documentation tool: {tool}")
