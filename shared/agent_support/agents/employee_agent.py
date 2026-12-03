"""Employee Management Agent (HR): receives a task from the Orchestrator, asks the LLM which tools
to use, VALIDATES the plan, runs the tools, and returns ONE structured, guarded result.

Safety model (what stops a bad/hijacked LLM from doing damage):
  1. Role-filtered tool catalog  - the LLM is only shown tools the caller's role may use.
  2. Plan validation             - unknown/forbidden tools, too many steps -> PLAN_REJECTED (nothing runs).
  3. Tools re-check RBAC + validate every argument (extra fields rejected).
  4. Tool results are never sent back to the LLM -> data (e.g. an employee name) can't inject instructions.
  5. Writes need a signed confirmation (HMAC) bound to the user, the exact steps, and a TTL.
"""
import hashlib
import hmac
import json
import logging
import os
import time
from typing import Callable, Optional

from pydantic import ValidationError

from shared.hr_support.hr import TOOLS, config
from shared.hr_support.hr.core import CallerContext, write_audit

from .answer import compose_answer
from .contracts import AgentRequest, BaseAgent, StructuredResult
from .guardrails import check_input, check_output
from .llm import LLMError, LLMFormatError, LLMUnavailable, extract_json
from .planner import (MAX_STEPS, REPAIR_NOTE, Plan, PlanError, build_system_prompt,
                      build_user_prompt, rule_based_plan, validate_plan)

log = logging.getLogger("smarterp.agent.hr")

HR_TOOL_DESCRIPTIONS = {
    "get_employee": "Look up one employee by employee_id or email.",
    "create_employee": "Create a new employee (WRITES data).",
    "update_employee": "Change an employee's full_name, email, role or active flag (WRITES data).",
    "assign_department": "Move an employee to another department (WRITES data).",
    "get_payroll_summary": "Payroll for one employee, or an aggregate for a department/company, for a pay period (default: latest).",
    "calculate_payroll": "Calculate an employee's payroll for a period. persist=false is a dry run; persist=true saves (WRITES data).",
    "calculate_attendance_summary": "Attendance statistics for one employee, or a department/company, between two dates.",
    "submit_leave_request": "Submit a leave request (annual/sick/unpaid) between two dates (WRITES data).",
    "calculate_performance_metrics": "Performance score and rating for one employee for a quarter (default: latest).",
    "analyze_workforce_capacity": "Capacity, utilisation, overloaded and underutilised employees for a department or the company.",
    "generate_hr_report": "HR report: headcount, attendance, leave, payroll, performance or executive_summary.",
}
# The 3 non-HR tools in smarterp_hr (get_supplier, get_purchase_order_status, update_order_status)
# are intentionally NOT here: they belong to the Procurement / Sales agents.


class EmployeeManagementAgent(BaseAgent):
    name = "employee_management"
    label = "Employee Management Agent"
    description = ("HR: employees, departments, payroll, attendance, leave requests, "
                   "performance, workforce capacity and HR reports.")
    keywords = ("employee", "employees", "staff", "hr", "payroll", "salary", "attendance", "leave", "vacation",
                "department", "headcount", "performance", "capacity", "hire", "onboard",
                "موظف", "الموظف", "مرتب", "راتب", "إجازة", "اجازة", "حضور", "قسم", "أداء")
    id_prefixes = ("EMP-", "DPT-", "LV-")

    def __init__(self, db, llm=None, *, max_steps: int = MAX_STEPS, plan_secret: Optional[bytes] = None,
                 plan_ttl_seconds: int = 600, clock: Callable[[], float] = time.time,
                 summarize: bool = False):
        self.db, self.llm, self.max_steps = db, llm, max_steps
        self.summarize = summarize          # True => 2nd LLM call writes a readable answer (data.answer)
        self._secret = plan_secret or os.environ.get("AGENT_PLAN_SECRET", "").encode() or os.urandom(32)
        self._ttl, self.clock = plan_ttl_seconds, clock
        self._tools = {n: (TOOLS[n], d) for n, d in HR_TOOL_DESCRIPTIONS.items()}

    # ------------------------------------------------------------ extension point for teammates' tools
    def register_tool(self, fn, description: str):
        """Add e.g. Alaa's record_attendance / check_leave_balance once delivered. The function must use the
        same @tool decorator contract (tool_name, roles, input_schema, write)."""
        for attr in ("tool_name", "roles", "input_schema", "write"):
            if not hasattr(fn, attr):
                raise ValueError(f"{getattr(fn, '__name__', fn)} does not follow the @tool contract (missing {attr})")
        self._tools[fn.tool_name] = (fn, description)

    def visible_tools(self, caller: CallerContext) -> dict:
        return {n: (fn, d) for n, (fn, d) in self._tools.items() if caller.role in fn.roles}

    # ------------------------------------------------------------ public entry point
    def run(self, request, ctx) -> StructuredResult:
        try:
            caller = ctx if isinstance(ctx, CallerContext) else CallerContext(**ctx)
        except Exception:
            corr = (ctx.get("correlation_id") if isinstance(ctx, dict) else None) or "unverified"
            return StructuredResult(agent=self.name, status="error", error_code="UNVERIFIED_CALLER",
                                    message="Caller context is missing or invalid.", correlation_id=str(corr))
        try:
            req = request if isinstance(request, AgentRequest) else AgentRequest(**request)
        except (ValidationError, TypeError):
            return self._res(caller, "error", error_code="VALIDATION_ERROR", message="Invalid agent request.")
        try:
            res = self._run(req, caller)
        except Exception:
            log.exception("HR agent crashed")
            res = self._res(caller, "error", error_code="INTERNAL_ERROR",
                            message="Unexpected error. No changes were made.")
        res = check_output(res)
        self._audit(caller, req, res)
        return res

    # ------------------------------------------------------------ core flow
    def _run(self, req: AgentRequest, caller: CallerContext) -> StructuredResult:
        visible = self.visible_tools(caller)
        if not visible:
            return self._res(caller, "error", error_code="PERMISSION_DENIED",
                             message="Your role has no HR tools available.")
        if req.params.get("approved_plan") is not None:
            return self._run_approved(req, caller, visible)

        chk = check_input(req.task)
        if not chk.ok:
            return self._res(caller, "error", error_code=chk.code, message=chk.reason)
        try:
            plan, planner, warnings = self._make_plan(chk.cleaned, caller, visible)
        except PlanError as e:
            return self._res(caller, "error", error_code=e.code, message=e.message,
                             warnings=chk.warnings)
        warnings = chk.warnings + warnings

        if plan.clarification:
            return self._res(caller, "needs_clarification", message=plan.clarification, warnings=warnings,
                             metadata={"planner": planner})
        if plan.unsupported:
            return self._res(caller, "error", error_code="OUT_OF_SCOPE", message=plan.unsupported,
                             warnings=warnings, metadata={"planner": planner})

        if any(self._is_write(visible, s) for s in plan.steps):
            return self._pending_confirmation(caller, plan, visible, planner, warnings)
        return self._execute(caller, plan, visible, planner, warnings, stop_on_error=False, task=chk.cleaned)

    # ------------------------------------------------------------ planning (LLM + fallback)
    def _make_plan(self, task: str, caller, visible):
        warnings: list = []
        if self.llm is None:
            return rule_based_plan(task, caller, set(visible)), "rule_based", warnings
        system = build_system_prompt(self.label, visible, caller, config.today(), self.max_steps)
        user = build_user_prompt(task)
        for attempt in range(2):                                    # 1 try + 1 repair
            try:
                raw = self.llm.complete(system, user if attempt == 0 else user + "\n\n" + REPAIR_NOTE)
                return validate_plan(extract_json(raw), set(visible), self.max_steps), "llm", warnings
            except LLMFormatError as e:
                log.warning("LLM output unusable (attempt %s): %s", attempt + 1, e)
                continue
            except LLMUnavailable as e:
                log.warning("LLM unavailable: %s", e)
                warnings.append(f"The AI planner is unavailable ({e}); used limited rule-based mode.")
                return rule_based_plan(task, caller, set(visible)), "rule_based", warnings
            except LLMError as e:
                log.warning("LLM error: %s", e)
                break
        warnings.append("The AI planner returned unusable output; used limited rule-based mode.")
        return rule_based_plan(task, caller, set(visible)), "rule_based", warnings

    # ------------------------------------------------------------ writes need confirmation
    @staticmethod
    def _is_write(visible, step) -> bool:
        fn = visible[step.tool][0]
        if not fn.write:
            return False
        if step.tool == "calculate_payroll" and step.args.get("persist") in (None, False):
            return False                                            # dry run only reads
        return True

    def _sign(self, user_id: str, steps: list, issued_at: int) -> str:
        msg = json.dumps({"u": user_id, "s": steps, "t": issued_at}, sort_keys=True, separators=(",", ":"))
        return hmac.new(self._secret, msg.encode(), hashlib.sha256).hexdigest()

    def _pending_confirmation(self, caller, plan: Plan, visible, planner, warnings):
        steps = [{"tool": s.tool, "args": s.args, "reason": s.reason} for s in plan.steps]
        issued = int(self.clock())
        pending = [f"{s['tool']}({', '.join(f'{k}={v!r}' for k, v in s['args'].items())})"[:300] for s in steps]
        return self._res(
            caller, "approval_required", error_code="CONFIRMATION_REQUIRED",
            message="This request changes data. Please confirm these actions: " + "; ".join(pending),
            data={"pending_actions": pending,
                  "plan": {"steps": steps, "issued_at": issued, "plan_id": self._sign(caller.user_id, steps, issued)},
                  "how_to_confirm": "Call the agent again with params={'approved_plan': <plan>}"},
            warnings=warnings, metadata={"planner": planner, "tools_planned": [s["tool"] for s in steps]})

    def _run_approved(self, req, caller, visible) -> StructuredResult:
        p = req.params["approved_plan"]
        try:
            steps, issued, sig = p["steps"], int(p["issued_at"]), str(p["plan_id"])
        except (KeyError, TypeError, ValueError):
            return self._res(caller, "error", error_code="INVALID_APPROVAL", message="Malformed approved plan.")
        if not hmac.compare_digest(self._sign(caller.user_id, steps, issued), sig):
            return self._res(caller, "error", error_code="INVALID_APPROVAL",
                             message="The approved plan was changed or was not issued to you.")
        if self.clock() - issued > self._ttl:
            return self._res(caller, "error", error_code="PLAN_EXPIRED",
                             message="The confirmation expired; please make the request again.")
        try:
            plan = validate_plan({"steps": steps}, set(visible), self.max_steps)
        except (PlanError, LLMError) as e:
            return self._res(caller, "error", error_code=getattr(e, "code", "PLAN_REJECTED"),
                             message=getattr(e, "message", str(e)))
        return self._execute(caller, plan, visible, "approved_plan", [], stop_on_error=True,
                             task="(the user confirmed the planned actions)")

    # ------------------------------------------------------------ execution + consolidation
    def _execute(self, caller, plan: Plan, visible, planner, warnings, stop_on_error: bool, task: str = ""):
        results = []
        for i, s in enumerate(plan.steps, 1):
            r = visible[s.tool][0](self.db, caller, dict(s.args))      # payload-dict style: no kwarg collisions
            results.append({"step": i, "tool": s.tool, "reason": s.reason, "status": r["status"],
                            "message": r["message"], "error_code": r["error_code"],
                            "details": r["details"], "data": r["data"]})
            warnings = warnings + [w for w in r["warnings"]]
            results[-1]["_evidence"] = r["evidence"]
            if stop_on_error and r["status"] != "success":
                break
        evidence = [e for r in results for e in r.pop("_evidence")]
        statuses = [r["status"] for r in results]
        if all(s == "success" for s in statuses):
            status, code = "success", None
        elif "approval_required" in statuses:
            status, code = "approval_required", next(r["error_code"] for r in results if r["status"] == "approval_required")
        elif "success" in statuses:
            status, code = "partial", None
        elif all(s == "insufficient_evidence" for s in statuses):
            status, code = "insufficient_evidence", results[0]["error_code"]
        else:
            status, code = "error", next(r["error_code"] for r in results if r["status"] == "error")
        if len(results) < len(plan.steps):
            warnings = warnings + [f"Stopped after step {len(results)}; {len(plan.steps) - len(results)} step(s) not executed."]
        message = " | ".join(f"{r['tool']}: {r['message']}" for r in results) if len(results) > 1 else results[0]["message"]
        data, summarized = {"steps": results}, False
        if self.summarize and self.llm is not None and status in ("success", "partial"):
            answer = compose_answer(self.llm, task, results, warnings)
            if answer:
                data["answer"], summarized = answer, True
            else:
                warnings = warnings + ["Could not write a summary; see the tool results."]
        return self._res(caller, status, message=message, error_code=code, data=data,
                         warnings=warnings, evidence=evidence,
                         metadata={"planner": planner, "tools_used": [r["tool"] for r in results],
                                   "summarized": summarized})

    # ------------------------------------------------------------ helpers
    def _res(self, caller, status, **kw) -> StructuredResult:
        return StructuredResult(agent=self.name, status=status, correlation_id=caller.correlation_id, **kw)

    def _audit(self, caller, req, res: StructuredResult):
        outcome = {"success": "success", "partial": "partial", "approval_required": "pending",
                   "needs_clarification": "clarification"}.get(res.status, "failure")
        write_audit(self.db, actor=caller.user_id, corr=caller.correlation_id, agent=self.label,
                    tool="agent.run", action=f"{res.metadata.get('planner', 'n/a')}:{res.status}",
                    outcome=outcome,
                    details={"task": req.task[:200], "tools": res.metadata.get("tools_used")
                             or res.metadata.get("tools_planned"), "error_code": res.error_code})
