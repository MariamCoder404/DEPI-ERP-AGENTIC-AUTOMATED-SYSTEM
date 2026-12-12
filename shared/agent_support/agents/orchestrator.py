"""Orchestrator SKELETON (Milestone 3).  Does: verify caller -> input guardrail -> route -> call agent
(never crashes) -> output guardrail -> audit.   Does NOT yet do (Milestone 4): LLM task planning,
splitting one prompt into several sub-tasks, multi-agent consolidation, clarification dialogues.
Plug an LLM router in later by implementing `Router.route(task, agents) -> [(agent_name, score), ...]`."""
import logging
import re
import uuid
from typing import Optional

from pydantic import ValidationError

from shared.hr_support.hr.core import CallerContext, write_audit

from .contracts import AgentRequest, BaseAgent, StructuredResult
from .guardrails import check_input, check_output

log = logging.getLogger("smarterp.orchestrator")


class _OrchestratorAuditFailure(Exception):
    """Internal signal raised when fail-closed audit persistence fails."""


class KeywordRouter:
    """Score = 1 per distinct keyword hit + 3 per record-id prefix hit (EMP-001, PO-003, ...)."""
    def route(self, task: str, agents: dict) -> list:
        t, scored = task.lower(), []
        for name, ag in agents.items():
            score = 0
            for kw in ag.keywords:
                k = kw.lower()
                if (re.search(r"\b" + re.escape(k), t) if k.isascii() else k in t):
                    score += 1
            for pre in ag.id_prefixes:
                if re.search(r"\b" + re.escape(pre.lower()) + r"\d+", t):
                    score += 3
            if score:
                scored.append((name, score))
        return sorted(scored, key=lambda x: -x[1])


class Orchestrator:
    name = "orchestrator"

    def __init__(self, agents: Optional[list] = None, router=None, db=None, audit_sink=None):
        self.agents: dict = {}
        self.router = router or KeywordRouter()
        self.db = db
        self.audit_sink = audit_sink
        for a in agents or []:
            self.register(a)

    def register(self, agent: BaseAgent):
        """Register or REPLACE an agent by name (swap a stub for the real one: one line)."""
        if not agent.name:
            raise ValueError("agent.name is required")
        self.agents[agent.name] = agent

    # ------------------------------------------------------------------
    def _emit(
        self,
        *,
        correlation_id: str,
        event_type: str,
        status: str,
        summary: str,
        parent_event_id: Optional[str] = None,
        agent_name: str = "orchestrator",
        tool_name: str = "",
        action: str = "",
        actor_id: Optional[str] = None,
        auth_verified: bool = False,
        error_code: Optional[str] = None,
        audit_metadata: Optional[dict] = None,
        inputs=None,
        outputs=None,
        warnings_out: Optional[list[str]] = None,
    ) -> Optional[str]:
        if self.audit_sink is None:
            return None
        meta = {"component": "orchestrator", **(audit_metadata or {})}
        try:
            if hasattr(self.audit_sink, "log_event"):
                ev = self.audit_sink.log_event(
                    correlation_id=correlation_id,
                    event_type=event_type,
                    status=status,
                    summary=summary,
                    parent_event_id=parent_event_id,
                    agent_name=agent_name,
                    tool_name=tool_name,
                    action=action,
                    actor_id=actor_id,
                    auth_verified=bool(auth_verified),
                    caller_roles=[],
                    error_code=error_code,
                    audit_metadata=meta,
                    inputs=inputs,
                    outputs=outputs,
                )
                return getattr(ev, "event_id", None)
            self.audit_sink.log(
                correlation_id=correlation_id,
                tool_name=tool_name or f"orchestrator:{event_type}",
                caller_roles=[],
                actor_id=actor_id,
                auth_verified=bool(auth_verified),
                status=status,
                error_code=error_code,
                summary=summary,
                inputs=inputs,
                outputs=outputs,
                audit_metadata=meta,
            )
        except Exception as exc:
            log.exception("Orchestrator audit_sink failed for event %s", event_type)
            if getattr(self.audit_sink, "fail_closed", False):
                raise _OrchestratorAuditFailure(str(exc)) from exc
            if warnings_out is not None:
                warnings_out.append(f"Audit persistence warning ({event_type}): {exc}")
        return None

    def handle(self, request, ctx) -> StructuredResult:
        try:
            caller = ctx if isinstance(ctx, CallerContext) else CallerContext(**ctx)
        except Exception:
            internal_corr = f"corr-{uuid.uuid4().hex[:12]}"
            invalid_warnings: list[str] = []
            try:
                req_ev_id = self._emit(
                    correlation_id=internal_corr,
                    event_type="request_received",
                    status="error",
                    summary="Caller context is missing or invalid.",
                    action="receive",
                    actor_id=None,
                    error_code="UNVERIFIED_CALLER",
                    warnings_out=invalid_warnings,
                )
                self._emit(
                    correlation_id=internal_corr,
                    event_type="request_failed",
                    status="error",
                    summary="Caller context is missing or invalid.",
                    parent_event_id=req_ev_id,
                    action="complete",
                    actor_id=None,
                    error_code="UNVERIFIED_CALLER",
                    warnings_out=invalid_warnings,
                )
            except _OrchestratorAuditFailure:
                return check_output(
                    StructuredResult(
                        agent=self.name,
                        status="error",
                        error_code="AUDIT_PERSISTENCE_FAILED",
                        message="Audit persistence failed; request aborted.",
                        correlation_id=internal_corr,
                    )
                )
            return check_output(
                StructuredResult(
                    agent=self.name,
                    status="error",
                    error_code="UNVERIFIED_CALLER",
                    message="Caller context is missing or invalid.",
                    correlation_id=internal_corr,
                    warnings=invalid_warnings,
                )
            )

        audit_warnings: list[str] = []
        try:
            req_ev_id = self._emit(
                correlation_id=caller.correlation_id,
                event_type="request_received",
                status="received",
                summary="Request received by Orchestrator.",
                action="receive",
                actor_id=caller.user_id,
                audit_metadata={"caller_department_id": caller.department_id},
                warnings_out=audit_warnings,
            )

            try:
                req = request if isinstance(request, AgentRequest) else AgentRequest(**request)
            except (ValidationError, TypeError):
                return self._finish(
                    caller,
                    None,
                    self._res(caller, "error", error_code="VALIDATION_ERROR", message="Invalid request."),
                    parent_event_id=req_ev_id,
                    audit_warnings=audit_warnings,
                )

            chk = check_input(req.task)
            self._emit(
                correlation_id=caller.correlation_id,
                event_type="input_guardrail_completed",
                status="passed" if chk.ok else "error",
                summary="Input guardrail passed." if chk.ok else (chk.reason or "Input guardrail blocked request."),
                parent_event_id=req_ev_id,
                action="input_guardrail",
                actor_id=caller.user_id,
                error_code=None if chk.ok else chk.code,
                audit_metadata={"component": "orchestrator_input_guardrail", "warnings_count": len(chk.warnings)},
                warnings_out=audit_warnings,
            )
            if not chk.ok:
                return self._finish(
                    caller,
                    req,
                    self._res(caller, "error", error_code=chk.code, message=chk.reason),
                    parent_event_id=req_ev_id,
                    audit_warnings=audit_warnings,
                )

            target, candidates = self._pick(req, chk.cleaned)
            if target is None:
                self._emit(
                    correlation_id=caller.correlation_id,
                    event_type="agent_routed",
                    status="needs_clarification",
                    summary="Routing ambiguous or no matching agent.",
                    parent_event_id=req_ev_id,
                    action="route",
                    actor_id=caller.user_id,
                    audit_metadata={"candidates": candidates},
                    warnings_out=audit_warnings,
                )
                msg = ("I'm not sure which area you mean. I can help with: " +
                       "; ".join(f"{n} ({a.description})" for n, a in self.agents.items()) +
                       ". Could you rephrase?") if not candidates else (
                       "Your request matches several areas (" + ", ".join(n for n, _ in candidates) +
                       "). Please say which one you mean (multi-area requests will be split automatically in Milestone 4).")
                return self._finish(
                    caller,
                    req,
                    self._res(caller, "needs_clarification", message=msg,
                              metadata={"routing": {"candidates": candidates}}),
                    parent_event_id=req_ev_id,
                    audit_warnings=audit_warnings,
                )

            self._emit(
                correlation_id=caller.correlation_id,
                event_type="agent_routed",
                status="routed",
                summary=f"Routed request to agent '{target}'.",
                parent_event_id=req_ev_id,
                agent_name=target,
                action="route",
                actor_id=caller.user_id,
                audit_metadata={"selected_agent": target, "candidates": candidates},
                warnings_out=audit_warnings,
            )
        except _OrchestratorAuditFailure:
            return check_output(
                self._res(
                    caller,
                    "error",
                    error_code="AUDIT_PERSISTENCE_FAILED",
                    message="Audit persistence failed; request aborted.",
                )
            )

        res = self._call(self.agents[target], req, caller)
        res = res.model_copy(update={"metadata": {**res.metadata,
                                                  "routing": {"agent": target, "candidates": candidates}}})
        return self._finish(caller, req, res, parent_event_id=req_ev_id, audit_warnings=audit_warnings)

    def _pick(self, req: AgentRequest, task: str):
        hint = req.params.get("agent")
        if isinstance(hint, str) and hint in self.agents:             # e.g. confirmation round-trip
            return hint, [(hint, 99)]
        ranked = self.router.route(task, self.agents)
        if not ranked:
            return None, []
        if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
            return None, [r for r in ranked if r[1] == ranked[0][1]]
        return ranked[0][0], ranked

    def _call(self, agent: BaseAgent, req: AgentRequest, caller: CallerContext) -> StructuredResult:
        try:
            out = agent.run(req, caller)
            return out if isinstance(out, StructuredResult) else StructuredResult.model_validate(out)
        except ValidationError:
            log.error("agent %s returned an invalid result", agent.name)
            return self._res(caller, "error", error_code="INVALID_AGENT_OUTPUT",
                             message=f"Agent '{agent.name}' returned an invalid result.")
        except Exception:
            log.exception("agent %s crashed", agent.name)
            return self._res(caller, "error", error_code="AGENT_FAILURE",
                             message=f"Agent '{agent.name}' failed. No result was produced.")

    # ------------------------------------------------------------------
    def _res(self, caller, status, **kw) -> StructuredResult:
        return StructuredResult(agent=self.name, status=status,
                                correlation_id=caller.correlation_id if caller else "unverified", **kw)

    def _finish(
        self,
        caller,
        req,
        res: StructuredResult,
        parent_event_id: Optional[str] = None,
        audit_warnings: Optional[list[str]] = None,
    ) -> StructuredResult:
        if audit_warnings:
            res = res.model_copy(update={"warnings": list(res.warnings) + list(audit_warnings)})
        res = check_output(res)
        routed = res.metadata.get("routing", {}).get("agent", "none")
        # Propagate agent verification state ONLY when explicitly True in trusted result metadata.
        agent_auth_verified = res.metadata.get("auth_verified") is True
        finish_warnings: list[str] = []
        try:
            self._emit(
                correlation_id=caller.correlation_id,
                event_type="request_output_guardrail_completed",
                status=res.status,
                summary="Orchestrator output guardrail completed.",
                parent_event_id=parent_event_id,
                agent_name=res.agent,
                action="output_guardrail",
                actor_id=caller.user_id,
                auth_verified=agent_auth_verified,
                error_code=res.error_code,
                audit_metadata={"component": "orchestrator_output_guardrail", "routed_agent": routed},
                warnings_out=finish_warnings,
            )
            final_event_type = "request_failed" if res.status == "error" else "request_completed"
            self._emit(
                correlation_id=caller.correlation_id,
                event_type=final_event_type,
                status=res.status,
                summary=res.message or f"Request finished with status '{res.status}'.",
                parent_event_id=parent_event_id,
                agent_name=res.agent,
                action="complete",
                actor_id=caller.user_id,
                auth_verified=agent_auth_verified,
                error_code=res.error_code,
                outputs={"status": res.status, "error_code": res.error_code},
                audit_metadata={"component": "orchestrator", "routed_agent": routed},
                warnings_out=finish_warnings,
            )
        except _OrchestratorAuditFailure:
            return check_output(
                self._res(
                    caller,
                    "error",
                    error_code="AUDIT_PERSISTENCE_FAILED",
                    message="Audit persistence failed while finalizing request; trace may be incomplete.",
                )
            )
        if finish_warnings:
            res = check_output(
                res.model_copy(update={"warnings": list(res.warnings) + finish_warnings})
            )
        if self.db is not None:
            outcome = {"success": "success", "partial": "partial", "approval_required": "pending",
                       "needs_clarification": "clarification"}.get(res.status, "failure")
            write_audit(self.db, actor=caller.user_id, corr=caller.correlation_id, agent="Orchestrator",
                        tool="route", action=f"route:{routed}", outcome=outcome,
                        details={"task": (req.task[:200] if req else None), "status": res.status,
                                 "error_code": res.error_code})
        return res
