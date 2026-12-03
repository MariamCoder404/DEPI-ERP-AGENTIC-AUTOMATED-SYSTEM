"""
Knowledge & Document Agent (Milestone 3)
========================================
Deterministic ``BaseAgent`` integrating Abdelrahman's six M1/M2 tools into
the shared ``shared.agent_support.agents`` Orchestrator via a fail-closed ContextBridge
and lossless ResponseAdapter.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Optional

from pydantic import BaseModel, ValidationError
from shared.agent_support.agents.contracts import AgentRequest, BaseAgent, StructuredResult
from shared.agent_support.agents.guardrails import check_input, check_output
from shared.hr_support.hr.core import CallerContext

from abdelrahman.milestone_1.schemas.m1_schemas import (
    ExtractDocumentInput,
    RetrievePolicyInput,
    ValidatePolicyInput,
)
from abdelrahman.milestone_1.tools.document_tools import extract_document_data
from abdelrahman.milestone_1.tools.policy_tools import (
    retrieve_policy,
    validate_policy_compliance,
)
from abdelrahman.milestone_2.schemas.invoice_schemas import ReconcileInvoiceInput
from abdelrahman.milestone_2.schemas.matching_schemas import (
    DetectDuplicatesInput,
    MatchRecordsInput,
)
from abdelrahman.milestone_2.tools.invoice_tools import reconcile_supplier_invoice
from abdelrahman.milestone_2.tools.record_matching_tools import (
    detect_duplicates,
    match_records,
)
from abdelrahman.milestone_1.utils.audit_logger import AuditSink
from abdelrahman.milestone_3.context_bridge import ContextBridge, TrustedAuthProvider
from abdelrahman.milestone_3.response_adapter import adapt_tool_response

log = logging.getLogger("smarterp.agent.knowledge_document")

ToolSpec = tuple[type[BaseModel], Callable[..., Any], bool]

# Explicit allowlist: (input_schema, callable, requires_auth_fields)
ALLOWED_TOOLS: dict[str, ToolSpec] = {
    "retrieve_policy": (RetrievePolicyInput, retrieve_policy, True),
    "validate_policy_compliance": (ValidatePolicyInput, validate_policy_compliance, True),
    "extract_document_data": (ExtractDocumentInput, extract_document_data, False),
    "reconcile_supplier_invoice": (ReconcileInvoiceInput, reconcile_supplier_invoice, True),
    "detect_duplicates": (DetectDuplicatesInput, detect_duplicates, True),
    "match_records": (MatchRecordsInput, match_records, True),
}

_KNOWN_POLICY_DOMAINS = ("procurement", "finance", "hr", "inventory", "sales", "governance")


class KnowledgeDocumentAgent(BaseAgent):
    """Deterministic Knowledge & Document Agent (Milestone 3)."""

    name = "knowledge_document"
    description = "Company policies, contracts, document extraction/matching."
    keywords = (
        "policy",
        "policies",
        "contract",
        "document",
        "compliance",
        "clause",
        "سياسة",
        "عقد",
    )
    id_prefixes = ("POL-", "DOC-")

    def __init__(
        self,
        auth_provider: Optional[TrustedAuthProvider] = None,
        audit_sink: Optional[AuditSink] = None,
        audit_fail_closed: bool = True,
    ) -> None:
        self._bridge = ContextBridge(auth_provider=auth_provider)
        self._audit_sink = audit_sink
        self._audit_fail_closed = audit_fail_closed

    def run(self, request: AgentRequest, ctx: CallerContext) -> StructuredResult:
        """Execute a Knowledge & Document request without ever raising."""
        try:
            caller = ctx if isinstance(ctx, CallerContext) else CallerContext(**ctx)
        except Exception:
            corr = (
                ctx.get("correlation_id")
                if isinstance(ctx, dict) and ctx.get("correlation_id")
                else "unverified"
            )
            return check_output(
                StructuredResult(
                    agent=self.name,
                    status="error",
                    error_code="UNVERIFIED_CALLER",
                    message="Caller context is missing or invalid.",
                    correlation_id=str(corr),
                )
            )

        try:
            req = request if isinstance(request, AgentRequest) else AgentRequest(**request)
        except (ValidationError, TypeError):
            return check_output(
                self._err(caller, "VALIDATION_ERROR", "Invalid agent request.")
            )

        try:
            result, agent_started_id = self._execute(req, caller)
        except Exception:
            log.exception("KnowledgeDocumentAgent crashed unexpectedly")
            result = self._err(
                caller,
                "INTERNAL_ERROR",
                "Unexpected internal error. No data was modified.",
            )
            agent_started_id = None
        guarded_result = check_output(result)
        return self._emit_guardrail_audit(req, caller, guarded_result, parent_event_id=agent_started_id)

    def _emit_audit_event(
        self,
        *,
        correlation_id: str,
        event_type: str,
        status: str,
        summary: str,
        parent_event_id: Optional[str] = None,
        tool_name: str = "",
        action: str = "",
        actor_id: Optional[str] = None,
        auth_verified: bool = False,
        error_code: Optional[str] = None,
        audit_metadata: Optional[dict[str, Any]] = None,
        inputs: Any = None,
        outputs: Any = None,
    ) -> Optional[str]:
        """Emit an audit event to ``self._audit_sink``; return its event_id if created."""
        if self._audit_sink is None:
            return None
        meta = {
            "component": "knowledge_document_agent",
            **(audit_metadata or {}),
        }
        if hasattr(self._audit_sink, "log_event"):
            ev = self._audit_sink.log_event(
                correlation_id=correlation_id,
                event_type=event_type,
                status=status,
                summary=summary,
                parent_event_id=parent_event_id,
                agent_name=self.name,
                tool_name=tool_name,
                action=action,
                actor_id=actor_id,
                auth_verified=auth_verified,
                caller_roles=[],
                error_code=error_code,
                audit_metadata=meta,
                inputs=inputs,
                outputs=outputs,
            )
            return getattr(ev, "event_id", None)
        self._audit_sink.log(
            correlation_id=correlation_id,
            tool_name=tool_name or f"agent:{event_type}",
            caller_roles=[],
            actor_id=actor_id,
            auth_verified=auth_verified,
            status=status,
            error_code=error_code,
            summary=summary,
            inputs=inputs,
            outputs=outputs,
            audit_metadata=meta,
        )
        return None

    def _emit_guardrail_audit(
        self,
        req: AgentRequest,
        caller: CallerContext,
        result: StructuredResult,
        parent_event_id: Optional[str] = None,
    ) -> StructuredResult:
        """
        Persist the final agent output-guarded result to ``self._audit_sink``.

        Note: If audit persistence fails after a tool executes, the tool call is
        not rolled back (all six current M1/M2 tools are deterministic and read-only).
        """
        if self._audit_sink is None:
            return result
        tool_label = result.metadata.get("tool_name") or "dispatch"
        auth_verified = bool(result.metadata.get("auth_verified", False))
        try:
            self._emit_audit_event(
                correlation_id=result.correlation_id,
                event_type="agent_output_guardrail_completed",
                status=result.status,
                summary=result.message or f"KnowledgeDocumentAgent:{result.status}",
                parent_event_id=parent_event_id,
                tool_name=f"agent:{tool_label}",
                action="agent_output_guardrail",
                actor_id=caller.user_id,
                auth_verified=auth_verified,
                error_code=result.error_code,
                inputs={"task_length": len(req.task), "tool": req.params.get("tool")},
                outputs={"status": result.status, "error_code": result.error_code},
                audit_metadata={
                    "component": "agent_output_guardrail",
                    "agent_name": self.name,
                    "tool_name": tool_label,
                    "tool_status": result.metadata.get("tool_status"),
                    "approval_required": result.metadata.get("approval_required", False),
                    "caller_department_id": caller.department_id,
                },
            )
        except Exception as exc:
            log.exception("Persistent audit sink failed for correlation_id=%s", caller.correlation_id)
            if self._audit_fail_closed:
                return check_output(
                    self._err(
                        caller,
                        "AUDIT_PERSISTENCE_FAILED",
                        "Audit persistence failed; operation aborted under fail-closed policy.",
                        metadata={"tool_name": tool_label},
                    )
                )
            return check_output(
                result.model_copy(
                    update={
                        "warnings": list(result.warnings)
                        + [f"Audit persistence warning: {exc}"]
                    }
                )
            )
        return result

    def _execute(
        self, req: AgentRequest, caller: CallerContext
    ) -> tuple[StructuredResult, Optional[str]]:
        chk = check_input(req.task)
        if not chk.ok:
            return self._err(caller, chk.code or "INVALID_INPUT", chk.reason or "Invalid input."), None

        params = dict(req.params or {})
        raw_tool_args = params.get("tool_args", {})
        if not isinstance(raw_tool_args, dict):
            return (
                self._err(caller, "VALIDATION_ERROR", "params['tool_args'] must be a dictionary."),
                None,
            )

        forbidden = self._bridge.find_forbidden_auth_overrides(params, raw_tool_args)
        if forbidden:
            return (
                self._err(
                    caller,
                    "FORBIDDEN_AUTH_OVERRIDE",
                    f"Caller-supplied authentication overrides are forbidden: {', '.join(forbidden)}.",
                ),
                None,
            )

        tool_name, inferred_args, route_err = self._resolve_tool(req, chk.cleaned, raw_tool_args)
        if route_err is not None:
            return self._clarify_or_err(caller, route_err[0], route_err[1], route_err[2]), None

        assert tool_name is not None
        schema_cls, tool_fn, accepts_auth_fields = ALLOWED_TOOLS[tool_name]

        unknown_fields = sorted(set(raw_tool_args) - set(schema_cls.model_fields))
        if unknown_fields:
            return (
                self._err(
                    caller,
                    "VALIDATION_ERROR",
                    f"Unexpected parameter(s) for '{tool_name}': {', '.join(unknown_fields)}.",
                    metadata={"tool_name": tool_name, "unexpected_parameters": unknown_fields},
                ),
                None,
            )

        bridge_res = self._bridge.resolve(caller)
        if not bridge_res.allowed:
            return (
                self._err(
                    caller,
                    bridge_res.error_code or "UNVERIFIED_CALLER",
                    bridge_res.reason or "Caller authentication failed.",
                    metadata={"tool_name": tool_name, "auth_verified": False},
                ),
                None,
            )

        if tool_name == "extract_document_data" and not bridge_res.auth_verified:
            return (
                self._err(
                    caller,
                    "UNVERIFIED_CALLER",
                    "Document extraction requires a verified authentication provider.",
                    metadata={
                        "tool_name": tool_name,
                        "auth_verified": False,
                        "blocked_at": "agent_boundary",
                    },
                ),
                None,
            )

        agent_started_id: Optional[str] = None
        audit_warnings: list[str] = []
        try:
            agent_started_id = self._emit_audit_event(
                correlation_id=caller.correlation_id,
                event_type="agent_execution_started",
                status="started",
                summary=f"KnowledgeDocumentAgent started '{tool_name}'.",
                tool_name=tool_name,
                action="agent_start",
                actor_id=caller.user_id,
                auth_verified=bridge_res.auth_verified,
                audit_metadata={
                    "component": "agent",
                    "tool_name": tool_name,
                    "caller_department_id": caller.department_id,
                },
            )
        except Exception as exc:
            log.exception("Failed to persist agent_execution_started")
            if self._audit_fail_closed:
                return (
                    self._err(
                        caller,
                        "AUDIT_PERSISTENCE_FAILED",
                        "Audit persistence failed; operation aborted under fail-closed policy.",
                        metadata={"tool_name": tool_name},
                    ),
                    None,
                )
            audit_warnings.append(f"Audit persistence warning: {exc}")

        payload: dict[str, Any] = {**inferred_args, **raw_tool_args}
        payload["correlation_id"] = caller.correlation_id
        if accepts_auth_fields:
            payload["caller_roles"] = list(bridge_res.tool_caller_roles)
            payload["auth_context"] = bridge_res.auth_context

        try:
            validated_input = schema_cls(**payload)
        except ValidationError as exc:
            missing = [
                ".".join(str(loc) for loc in err["loc"])
                for err in exc.errors()
                if err.get("type") == "missing"
            ]
            if missing:
                return (
                    StructuredResult(
                        agent=self.name,
                        status="needs_clarification",
                        error_code="MISSING_PARAMETERS",
                        message=(
                            f"Missing required parameter(s) for '{tool_name}': "
                            f"{', '.join(missing)}."
                        ),
                        warnings=list(chk.warnings) + audit_warnings,
                        correlation_id=caller.correlation_id,
                        metadata={
                            "tool_name": tool_name,
                            "missing_parameters": missing,
                            "auth_verified": bridge_res.auth_verified,
                        },
                    ),
                    agent_started_id,
                )
            return (
                self._err(
                    caller,
                    "VALIDATION_ERROR",
                    f"Invalid parameters for '{tool_name}'.",
                    metadata={"tool_name": tool_name, "auth_verified": bridge_res.auth_verified},
                ),
                agent_started_id,
            )

        tool_started_id: Optional[str] = None
        try:
            tool_started_id = self._emit_audit_event(
                correlation_id=caller.correlation_id,
                event_type="tool_execution_started",
                status="started",
                summary=f"Invoking tool '{tool_name}'.",
                parent_event_id=agent_started_id,
                tool_name=tool_name,
                action="tool_start",
                actor_id=caller.user_id,
                auth_verified=bridge_res.auth_verified,
                audit_metadata={"component": "tool", "tool_name": tool_name},
            )
        except Exception as exc:
            log.exception("Failed to persist tool_execution_started")
            if self._audit_fail_closed:
                return (
                    self._err(
                        caller,
                        "AUDIT_PERSISTENCE_FAILED",
                        "Audit persistence failed; operation aborted under fail-closed policy.",
                        metadata={"tool_name": tool_name},
                    ),
                    agent_started_id,
                )
            audit_warnings.append(f"Audit persistence warning: {exc}")

        try:
            raw_response = tool_fn(validated_input)
        except Exception as tool_exc:
            log.exception("Tool '%s' raised an unexpected exception", tool_name)
            try:
                self._emit_audit_event(
                    correlation_id=caller.correlation_id,
                    event_type="tool_execution_completed",
                    status="error",
                    summary=f"Tool '{tool_name}' raised {type(tool_exc).__name__}.",
                    parent_event_id=tool_started_id or agent_started_id,
                    tool_name=tool_name,
                    action="tool_complete",
                    actor_id=caller.user_id,
                    auth_verified=bridge_res.auth_verified,
                    error_code="TOOL_EXECUTION_ERROR",
                    audit_metadata={"component": "tool", "tool_name": tool_name},
                )
            except Exception as audit_exc:
                log.exception("Failed to persist tool_execution_completed after tool exception")
                if self._audit_fail_closed:
                    return (
                        self._err(
                            caller,
                            "AUDIT_PERSISTENCE_FAILED",
                            "Audit persistence failed; operation aborted under fail-closed policy.",
                            metadata={"tool_name": tool_name},
                        ),
                        agent_started_id,
                    )
                audit_warnings.append(f"Audit persistence warning: {audit_exc}")

            res_err = self._err(
                caller,
                "TOOL_EXECUTION_ERROR",
                f"Tool '{tool_name}' failed to execute.",
                metadata={"tool_name": tool_name, "auth_verified": bridge_res.auth_verified},
            )
            if audit_warnings:
                res_err = res_err.model_copy(update={"warnings": list(res_err.warnings) + audit_warnings})
            return res_err, agent_started_id

        adapted = adapt_tool_response(
            tool_name=tool_name,
            response=raw_response,
            request_correlation_id=caller.correlation_id,
            agent_name=self.name,
            extra_warnings=list(chk.warnings) + list(bridge_res.warnings) + audit_warnings,
            extra_metadata={"auth_verified": bridge_res.auth_verified},
        )
        try:
            self._emit_audit_event(
                correlation_id=caller.correlation_id,
                event_type="tool_execution_completed",
                status=adapted.status,
                summary=adapted.message or f"Tool '{tool_name}' completed with status '{adapted.status}'.",
                parent_event_id=tool_started_id or agent_started_id,
                tool_name=tool_name,
                action="tool_complete",
                actor_id=caller.user_id,
                auth_verified=bridge_res.auth_verified,
                error_code=adapted.error_code,
                outputs={"status": adapted.status, "error_code": adapted.error_code},
                audit_metadata={
                    "component": "tool",
                    "tool_name": tool_name,
                    "tool_status": adapted.metadata.get("tool_status"),
                },
            )
        except Exception as audit_exc:
            log.exception("Failed to persist tool_execution_completed")
            if self._audit_fail_closed:
                return (
                    self._err(
                        caller,
                        "AUDIT_PERSISTENCE_FAILED",
                        "Audit persistence failed; operation aborted under fail-closed policy.",
                        metadata={"tool_name": tool_name},
                    ),
                    agent_started_id,
                )
            adapted = adapted.model_copy(
                update={"warnings": list(adapted.warnings) + [f"Audit persistence warning: {audit_exc}"]}
            )

        return adapted, agent_started_id

    def _resolve_tool(
        self,
        req: AgentRequest,
        cleaned_task: str,
        tool_args: dict[str, Any],
    ) -> tuple[Optional[str], dict[str, Any], Optional[tuple[str, str, str]]]:
        explicit_tool = req.params.get("tool")
        if explicit_tool is not None:
            if not isinstance(explicit_tool, str) or explicit_tool not in ALLOWED_TOOLS:
                return (
                    None,
                    {},
                    ("error", "UNKNOWN_TOOL", f"Unknown or disallowed tool '{explicit_tool}'."),
                )
            return explicit_tool, {}, None

        # Conservative deterministic keyword dispatch when params["tool"] is omitted
        lower = cleaned_task.lower()
        hits: list[str] = []

        if re.search(r"\b(?:reconcile|reconciliation)\b", lower) and re.search(r"\binvoice\b|\binv-\d+\b", lower):
            hits.append("reconcile_supplier_invoice")
        if re.search(r"\bduplicates?\b|\bdeduplicate\b", lower):
            hits.append("detect_duplicates")
        if re.search(r"\bmatch\b", lower) and re.search(r"\brecords?\b", lower):
            hits.append("match_records")
        if re.search(r"\bextract\b|\bparse\b", lower) and re.search(r"\bdocument\b|\bdoc-\d+\b", lower):
            hits.append("extract_document_data")
        if re.search(r"\bcompliance\b|\bcompliant\b|\bvalidate\b", lower) and re.search(r"\bpolicy\b|\bpolicies\b", lower):
            hits.append("validate_policy_compliance")
        if not hits and (
            re.search(r"\bpol-\d+\b", lower)
            or re.search(r"\b(?:policy|policies|clause)\b", lower)
        ):
            hits.append("retrieve_policy")

        if len(hits) != 1:
            return (
                None,
                {},
                (
                    "needs_clarification",
                    "AMBIGUOUS_OR_UNKNOWN_OPERATION",
                    (
                        "Please specify which operation you want "
                        "(e.g. params={'tool': 'retrieve_policy', 'tool_args': {...}})."
                    ),
                ),
            )

        chosen = hits[0]
        inferred: dict[str, Any] = {}
        if chosen == "retrieve_policy":
            inferred["query"] = cleaned_task
            matched_domains = [d for d in _KNOWN_POLICY_DOMAINS if re.search(rf"\b{d}\b", lower)]
            if len(matched_domains) == 1:
                inferred["domain"] = matched_domains[0]
        elif chosen == "reconcile_supplier_invoice":
            m = re.search(r"\b(INV-\d+)\b", cleaned_task, re.IGNORECASE)
            if m:
                inferred["invoice_id"] = m.group(1).upper()

        return chosen, inferred, None

    def _err(
        self,
        caller: CallerContext,
        error_code: str,
        message: str,
        metadata: Optional[dict[str, Any]] = None,
    ) -> StructuredResult:
        return StructuredResult(
            agent=self.name,
            status="error",
            error_code=error_code,
            message=message,
            correlation_id=caller.correlation_id,
            metadata=metadata or {},
        )

    def _clarify_or_err(
        self,
        caller: CallerContext,
        status: str,
        error_code: str,
        message: str,
    ) -> StructuredResult:
        return StructuredResult(
            agent=self.name,
            status=status,  # type: ignore[arg-type]
            error_code=error_code,
            message=message,
            correlation_id=caller.correlation_id,
        )
