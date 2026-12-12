"""Employee Management Agent: routes requests, applies guardrails, executes authorized writes,
and verifies the work is done."""
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Optional

from app import config
from app.guardrails import check_input, check_output
from app.llm import LLMError
from app.prompts import build_system_prompt
from app.registry import ToolRegistry
from app.schemas import AgentResponse, CallerContext, ErrorCode, ToolCallRecord, ToolError, ToolResult

YES = {"yes", "y", "confirm", "ok", "okay", "approve", "نعم", "ايوه", "أيوه", "تمام", "موافق", "اكد", "أكد"}
NO = {"no", "n", "cancel", "stop", "لا", "الغاء", "إلغاء"}
_EMP_ID_RE = re.compile(r"\bEMP-\d{3}\b")


@dataclass
class Session:
    """One logged-in conversation. Keeps a short text history for follow-up requests."""
    history: list[dict] = field(default_factory=list)
    pending: Optional[dict] = None          # {"tool", "args", "summary"}


class EmployeeManagementAgent:
    def __init__(self, registry: ToolRegistry, llm, require_confirmation: bool = False):
        # The integrated SmartERP policy executes authorized writes immediately.
        # The optional flag remains only for backwards-compatible isolated tests.
        self.registry, self.llm, self.require_confirmation = registry, llm, require_confirmation

    # ------------------------------------------------------------------ #
    def handle(self, caller: CallerContext, session: Session, user_message: str) -> AgentResponse:
        cid = uuid.uuid4().hex[:12]

        # 1) answer to a pending confirmation ("yes" / "no")
        if session.pending:
            pending, session.pending = session.pending, None
            word = (user_message or "").strip().lower().strip(" .!؟?")
            if word in YES:
                return self._execute_write(caller, pending["tool"], pending["args"], cid)
            if word in NO:
                return AgentResponse(status="cancelled", correlation_id=cid,
                                     message="Cancelled. No change was made.")
            # anything else = a new request, the old pending change is dropped

        # 2) input guardrails
        check = check_input(user_message)
        if not check.allowed:
            self.registry.audit.log(cid, caller.employee_id, "input_guardrail", check.reason[:120], "denied")
            return AgentResponse(status="refused", message=check.reason, correlation_id=cid)
        text = check.text

        # 3) LLM <-> tool loop
        tools = self.registry.llm_tools(caller)
        names = [t["function"]["name"] for t in tools]
        messages = [{"role": "system", "content": build_system_prompt(caller, names)},
                    *session.history[-2 * config.HISTORY_TURNS:],
                    {"role": "user", "content": text}]
        records: list[ToolCallRecord] = []
        allowed_ids = {caller.employee_id, *_EMP_ID_RE.findall(text.upper())}
        last_ok_data, last_result = None, None

        for _ in range(config.MAX_AGENT_STEPS):
            try:
                msg = self.llm.chat(messages, tools)
            except LLMError as exc:
                return AgentResponse(status="error", correlation_id=cid, tool_calls=records,
                                     message=f"The AI service is unavailable right now ({exc}). Please try again.")

            if not msg.tool_calls:                                          # final answer
                final = check_output(msg.content, allowed_ids)
                if last_result is not None and not last_result.ok:
                    status = "denied" if last_result.error.code == ErrorCode.PERMISSION_DENIED else "error"
                elif not records and final.rstrip().endswith(("?", "؟")):
                    status = "clarification_needed"
                else:
                    status = "success"
                self._remember(session, text, final)
                return AgentResponse(status=status, message=final, correlation_id=cid,
                                     tool_calls=records, data=last_ok_data)

            messages.append({"role": "assistant", "content": msg.content or None, "tool_calls": [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                for c in msg.tool_calls]})

            for call in msg.tool_calls:
                try:
                    args = json.loads(call.arguments or "{}")
                    if not isinstance(args, dict):
                        raise ValueError
                except ValueError:
                    result = ToolResult(ok=False, tool=call.name, correlation_id=cid, error=ToolError(
                        code=ErrorCode.VALIDATION_ERROR, message="Tool arguments must be a JSON object."))
                else:
                    spec = self.registry.get(call.name)
                    if spec and spec.is_write:
                        preview = self.registry.execute(call.name, args, caller, cid, dry_run=True)
                        records.append(self._record(preview))
                        if preview.ok:
                            if not self.require_confirmation:
                                return self._execute_write(caller, call.name, args, cid, records, text, session)
                            session.pending = {"tool": call.name, "args": args}
                            reply = (f"Please confirm this change:\n- {preview.data['summary']}\n"
                                     f"Reply 'yes' to confirm or 'no' to cancel.")
                            self._remember(session, text, reply)
                            return AgentResponse(status="approval_required", message=reply, correlation_id=cid,
                                                 tool_calls=records, data=preview.data)
                        result = preview
                    else:
                        result = self.registry.execute(call.name, args, caller, cid)
                        records.append(self._record(result))
                last_result = result
                if result.ok:
                    last_ok_data = result.data
                    allowed_ids |= set(_EMP_ID_RE.findall(json.dumps(result.data, default=str)))
                messages.append({"role": "tool", "tool_call_id": call.id,
                                 "content": result.model_dump_json(exclude_none=True)})

        return AgentResponse(status="error", correlation_id=cid, tool_calls=records,
                             message="I couldn't complete this request. Please rephrase it or give more details.")

    # ------------------------------------------------------------------ #
    def _execute_write(self, caller, tool, args, cid, records=None, text=None, session=None) -> AgentResponse:
        """Run a confirmed write and report the VERIFIED outcome (read back from the data file)."""
        result = self.registry.execute(tool, args, caller, cid)
        records = (records or []) + [self._record(result)]
        if not result.ok:
            status = "denied" if result.error.code == ErrorCode.PERMISSION_DENIED else "error"
            return AgentResponse(status=status, correlation_id=cid, tool_calls=records,
                                 message=f"Not done: {result.error.message}")
        if result.verified:
            msg = f"Done and verified in the data file: {result.data['summary']}."
            status = "success"
        else:
            msg = f"The change was written but verification failed, please check the data: {result.data['summary']}."
            status = "error"
        if session is not None:
            self._remember(session, text, msg)
        return AgentResponse(status=status, message=msg, correlation_id=cid, tool_calls=records, data=result.data)

    @staticmethod
    def _record(r: ToolResult) -> ToolCallRecord:
        return ToolCallRecord(tool=r.tool, ok=r.ok, verified=r.verified,
                              error_code=r.error.code.value if r.error else None)

    @staticmethod
    def _remember(session: Session, user_text: str, reply: str) -> None:
        session.history += [{"role": "user", "content": user_text}, {"role": "assistant", "content": reply}]
        del session.history[:-2 * config.HISTORY_TURNS]
