"""Orchestrator SKELETON (Milestone 3).  Does: verify caller -> input guardrail -> route -> call agent
(never crashes) -> output guardrail -> audit.   Does NOT yet do (Milestone 4): LLM task planning,
splitting one prompt into several sub-tasks, multi-agent consolidation, clarification dialogues.
Plug an LLM router in later by implementing `Router.route(task, agents) -> [(agent_name, score), ...]`."""
import logging
import re
from typing import Optional

from pydantic import ValidationError

from smarterp_hr.core import CallerContext, write_audit

from .contracts import AgentRequest, BaseAgent, StructuredResult
from .guardrails import check_input, check_output

log = logging.getLogger("smarterp.orchestrator")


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

    def __init__(self, agents: Optional[list] = None, router=None, db=None):
        self.agents: dict = {}
        self.router = router or KeywordRouter()
        self.db = db
        for a in agents or []:
            self.register(a)

    def register(self, agent: BaseAgent):
        """Register or REPLACE an agent by name (swap a stub for the real one: one line)."""
        if not agent.name:
            raise ValueError("agent.name is required")
        self.agents[agent.name] = agent

    # ------------------------------------------------------------------
    def handle(self, request, ctx) -> StructuredResult:
        try:
            caller = ctx if isinstance(ctx, CallerContext) else CallerContext(**ctx)
        except Exception:
            return self._res(None, "error", error_code="UNVERIFIED_CALLER",
                             message="Caller context is missing or invalid.")
        try:
            req = request if isinstance(request, AgentRequest) else AgentRequest(**request)
        except (ValidationError, TypeError):
            return self._finish(caller, None, self._res(caller, "error", error_code="VALIDATION_ERROR",
                                                       message="Invalid request."))
        chk = check_input(req.task)
        if not chk.ok:
            return self._finish(caller, req, self._res(caller, "error", error_code=chk.code, message=chk.reason))

        target, candidates = self._pick(req, chk.cleaned)
        if target is None:
            msg = ("I'm not sure which area you mean. I can help with: " +
                   "; ".join(f"{n} ({a.description})" for n, a in self.agents.items()) +
                   ". Could you rephrase?") if not candidates else (
                   "Your request matches several areas (" + ", ".join(n for n, _ in candidates) +
                   "). Please say which one you mean (multi-area requests will be split automatically in Milestone 4).")
            return self._finish(caller, req, self._res(caller, "needs_clarification", message=msg,
                                                       metadata={"routing": {"candidates": candidates}}))
        res = self._call(self.agents[target], req, caller)
        res = res.model_copy(update={"metadata": {**res.metadata,
                                                  "routing": {"agent": target, "candidates": candidates}}})
        return self._finish(caller, req, res)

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

    def _finish(self, caller, req, res: StructuredResult) -> StructuredResult:
        res = check_output(res)
        if self.db is not None:
            routed = res.metadata.get("routing", {}).get("agent", "none")
            outcome = {"success": "success", "partial": "partial", "approval_required": "pending",
                       "needs_clarification": "clarification"}.get(res.status, "failure")
            write_audit(self.db, actor=caller.user_id, corr=caller.correlation_id, agent="Orchestrator",
                        tool="route", action=f"route:{routed}", outcome=outcome,
                        details={"task": (req.task[:200] if req else None), "status": res.status,
                                 "error_code": res.error_code})
        return res
