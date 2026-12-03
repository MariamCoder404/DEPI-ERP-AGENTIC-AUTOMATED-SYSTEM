"""Tool registry: one place that enforces RBAC, input validation, error handling and auditing."""
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Type

from pydantic import BaseModel, ValidationError

from app.audit import AuditLogger
from app.schemas import CallerContext, ErrorCode, ToolError, ToolException, ToolInput, ToolResult
from app.storage import CsvStore


@dataclass
class ToolContext:
    store: CsvStore
    reports_dir: Path


@dataclass
class ToolSpec:
    name: str
    description: str
    input_model: Type[ToolInput]
    handler: Callable[[ToolContext, CallerContext, Any, bool], dict]
    allowed_roles: set = field(default_factory=set)
    hr_only: bool = False          # only the HR manager may use it
    is_write: bool = False         # modifies data -> needs user confirmation in the agent


def _clean_schema(node: Any) -> Any:
    """Simplify a pydantic JSON-schema so any LLM tool-calling API accepts it."""
    if isinstance(node, dict):
        if "anyOf" in node:                       # Optional[X] -> X
            non_null = [n for n in node["anyOf"] if n.get("type") != "null"]
            if len(non_null) == 1:
                merged = {**{k: v for k, v in node.items() if k != "anyOf"}, **non_null[0]}
                return _clean_schema(merged)
        return {k: _clean_schema(v) for k, v in node.items() if k not in ("title", "default")}
    if isinstance(node, list):
        return [_clean_schema(v) for v in node]
    return node


def _fmt_validation_error(exc: ValidationError) -> str:
    parts = []
    for e in exc.errors():
        loc = ".".join(str(x) for x in e["loc"])
        msg = e["msg"].replace("Value error, ", "")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts)


class ToolRegistry:
    def __init__(self, ctx: ToolContext, audit: AuditLogger):
        self.ctx, self.audit = ctx, audit
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    @staticmethod
    def _allowed(spec: ToolSpec, caller: CallerContext) -> bool:
        if caller.role not in spec.allowed_roles:
            return False
        return caller.is_hr if spec.hr_only else True

    def visible_specs(self, caller: CallerContext) -> list[ToolSpec]:
        return [s for s in self._tools.values() if self._allowed(s, caller)]

    def llm_tools(self, caller: CallerContext) -> list[dict]:
        """Tool definitions sent to the LLM - only the tools this caller is allowed to use."""
        return [{
            "type": "function",
            "function": {
                "name": s.name,
                "description": s.description,
                "parameters": _clean_schema(s.input_model.model_json_schema()),
            },
        } for s in self.visible_specs(caller)]

    def execute(self, name: str, raw_args: dict, caller: CallerContext,
                correlation_id: str, dry_run: bool = False) -> ToolResult:
        def fail(code: ErrorCode, msg: str, outcome: str = "error") -> ToolResult:
            self.audit.log(correlation_id, caller.employee_id, name,
                           f"{json.dumps(raw_args, default=str)} -> {code.value}", outcome)
            return ToolResult(ok=False, tool=name, error=ToolError(code=code, message=msg),
                              dry_run=dry_run, correlation_id=correlation_id)

        spec = self._tools.get(name)
        if spec is None:
            return fail(ErrorCode.UNKNOWN_TOOL, f"Unknown tool '{name}'.")
        if not self._allowed(spec, caller):
            return fail(ErrorCode.PERMISSION_DENIED,
                        f"Your role ({caller.role}) is not allowed to use {name}.", "denied")
        try:
            args = spec.input_model.model_validate(raw_args if isinstance(raw_args, dict) else {})
        except ValidationError as exc:
            return fail(ErrorCode.VALIDATION_ERROR, _fmt_validation_error(exc))
        try:
            data = spec.handler(self.ctx, caller, args, dry_run)
        except ToolException as exc:
            return fail(exc.code, exc.message,
                        "denied" if exc.code == ErrorCode.PERMISSION_DENIED else "error")
        except Exception as exc:  # never leak internals to the LLM/user
            self.audit.log(correlation_id, caller.employee_id, name, f"internal: {type(exc).__name__}", "error")
            return ToolResult(ok=False, tool=name, dry_run=dry_run, correlation_id=correlation_id,
                              error=ToolError(code=ErrorCode.INTERNAL_ERROR,
                                              message="Unexpected internal error."))
        verified = data.pop("verified", None)
        if not dry_run:
            self.audit.log(correlation_id, caller.employee_id, name,
                           json.dumps(raw_args, default=str), "success")
        return ToolResult(ok=True, tool=name, data=data, verified=verified,
                          dry_run=dry_run, correlation_id=correlation_id)
