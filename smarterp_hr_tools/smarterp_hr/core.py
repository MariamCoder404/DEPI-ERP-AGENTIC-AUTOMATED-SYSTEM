"""Shared plumbing: caller context, structured result envelope, error codes,
and the @tool decorator that gives EVERY tool the same behaviour:

    verify caller -> check role -> validate input -> run in a transaction
    -> catch errors -> write audit event -> return a structured dict
"""
import functools
import json
import logging
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Annotated, Any, Callable, Literal, Optional

from pydantic import (BaseModel, BeforeValidator, ConfigDict, Field,
                      StringConstraints, ValidationError)

log = logging.getLogger("smarterp.tools")

# ------------------------------------------------------------------ error codes
class ErrorCode:
    UNVERIFIED_CALLER = "UNVERIFIED_CALLER"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    NOT_FOUND = "NOT_FOUND"
    DUPLICATE_RECORD = "DUPLICATE_RECORD"
    EMPLOYEE_INACTIVE = "EMPLOYEE_INACTIVE"
    ORDER_NOT_FOUND = "ORDER_NOT_FOUND"
    INVALID_STATUS = "INVALID_STATUS"
    INVALID_TRANSITION = "INVALID_TRANSITION"
    STATE_CONFLICT = "STATE_CONFLICT"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    SELF_APPROVAL_FORBIDDEN = "SELF_APPROVAL_FORBIDDEN"
    RECEIPT_REQUIRED = "RECEIPT_REQUIRED"
    INVALID_DATES = "INVALID_DATES"
    INVALID_PERIOD = "INVALID_PERIOD"
    LEAVE_OVERLAP = "LEAVE_OVERLAP"
    INSUFFICIENT_BALANCE = "INSUFFICIENT_BALANCE"
    NO_APPROVER = "NO_APPROVER"
    PAYROLL_NOT_FOUND = "PAYROLL_NOT_FOUND"
    PAYROLL_ALREADY_PAID = "PAYROLL_ALREADY_PAID"
    BASE_SALARY_UNKNOWN = "BASE_SALARY_UNKNOWN"
    NO_DATA = "NO_DATA"
    DB_ERROR = "DB_ERROR"
    INTERNAL_ERROR = "INTERNAL_ERROR"

DENIED_CODES = {ErrorCode.PERMISSION_DENIED, ErrorCode.SELF_APPROVAL_FORBIDDEN,
                ErrorCode.UNVERIFIED_CALLER}

# ------------------------------------------------------------------ reusable input types
def _upper(v):
    return v.strip().upper() if isinstance(v, str) else v

def _lower(v):
    return v.strip().lower() if isinstance(v, str) else v

def _iso_date(v):
    if isinstance(v, datetime):
        raise ValueError("expected a date string YYYY-MM-DD")
    if isinstance(v, date):
        return v
    if isinstance(v, str):
        return date.fromisoformat(v.strip())          # ValueError -> validation error
    raise ValueError("expected a date string YYYY-MM-DD")

EmpId = Annotated[str, StringConstraints(pattern=r"^EMP-\d{3}$"), BeforeValidator(_upper)]
DeptId = Annotated[str, StringConstraints(pattern=r"^DPT-\d{2}$"), BeforeValidator(_upper)]
SupId = Annotated[str, StringConstraints(pattern=r"^SUP-\d{3}$"), BeforeValidator(_upper)]
OrderId = Annotated[str, StringConstraints(pattern=r"^(PO|SO)-\d{3}$"), BeforeValidator(_upper)]
PayPeriod = Annotated[str, StringConstraints(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]          # 2026-10
QuarterPeriod = Annotated[str, StringConstraints(pattern=r"^\d{4}-Q[1-4]$"), BeforeValidator(_upper)]
Email = Annotated[str, StringConstraints(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=120),
                  BeforeValidator(_lower)]
IsoDate = Annotated[date, BeforeValidator(_iso_date)]


class StrictModel(BaseModel):
    """Inputs: unknown fields are rejected (catches typos / hallucinated args from agents)."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

# ------------------------------------------------------------------ caller context
Role = Literal["employee", "manager", "approver"]

class CallerContext(BaseModel):
    """Must come from the auth layer (JWT), NEVER from user text."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    user_id: EmpId
    role: Role
    department_id: DeptId
    correlation_id: str = Field(default_factory=lambda: f"corr-{uuid.uuid4().hex[:12]}")

# ------------------------------------------------------------------ result envelope
class ToolResult(BaseModel):
    """What EVERY tool returns (as a plain dict via model_dump)."""
    tool: str
    status: Literal["success", "error", "approval_required", "insufficient_evidence"]
    data: Optional[dict] = None
    message: str = ""
    error_code: Optional[str] = None
    details: Optional[Any] = None
    warnings: list = []
    evidence: list = []          # source record refs e.g. "purchase_orders:PO-001"
    correlation_id: str
    timestamp: str


class ToolError(Exception):
    """Raise inside a tool for any expected business failure."""
    def __init__(self, code: str, message: str, details: Any = None, status: str = "error"):
        super().__init__(message)
        self.code, self.message, self.details, self.status = code, message, details, status


@dataclass
class ToolOutput:
    """What a tool body returns on success."""
    data: dict
    message: str = ""
    warnings: list = field(default_factory=list)
    evidence: list = field(default_factory=list)
    status: str = "success"
    audit_action: Optional[str] = None


# ------------------------------------------------------------------ audit
def write_audit(db, *, actor, corr, agent, tool, action, outcome, details):
    try:
        db.execute(
            "INSERT INTO audit_events (event_id, correlation_id, actor, agent, tool, action,"
            " timestamp, outcome, details) VALUES (?,?,?,?,?,?,?,?,?)",
            (f"EVT-{uuid.uuid4().hex[:8]}", corr, actor, agent, tool, action,
             datetime.now(timezone.utc).isoformat(timespec="seconds"), outcome,
             json.dumps(details, default=str)[:2000]))
    except Exception:                               # auditing must never break a tool
        log.exception("audit write failed for tool %s", tool)


def _validation_details(err: ValidationError) -> list:
    return [{"field": ".".join(str(x) for x in e["loc"]) or "input",
             "message": e["msg"], "type": e["type"]} for e in err.errors()]


# ------------------------------------------------------------------ the decorator
def tool(name: str, input_model: type, roles: tuple, agent: str = "Employee Management Agent",
         write: bool = False):
    """Wrap a tool body `fn(db, caller, args) -> ToolOutput`.

    Public call style (agent-friendly):
        get_employee(db, ctx, employee_id="EMP-001")      # kwargs
        get_employee(db, ctx, {"employee_id": "EMP-001"})  # dict payload
    """
    def decorator(fn: Callable):
        @functools.wraps(fn)
        def wrapper(db, ctx, payload: Optional[dict] = None, **kwargs) -> dict:
            raw = {**(payload or {}), **kwargs}
            corr = (ctx.get("correlation_id") if isinstance(ctx, dict)
                    else getattr(ctx, "correlation_id", None)) or f"corr-{uuid.uuid4().hex[:12]}"
            actor = "unknown"

            def finish(*, status="error", data=None, message="", code=None, details=None,
                       warnings=(), evidence=(), action=None):
                if status == "success":
                    outcome = "success"
                elif status == "approval_required":
                    outcome = "pending"
                elif code in DENIED_CODES:
                    outcome = "denied"
                else:
                    outcome = "failure"
                write_audit(db, actor=actor, corr=corr, agent=agent, tool=name,
                            action=action or (f"error:{code}" if code else ("write" if write else "read")),
                            outcome=outcome,
                            details={"input": raw, "message": message, "error_code": code})
                return ToolResult(
                    tool=name, status=status, data=data, message=message, error_code=code,
                    details=details, warnings=list(warnings), evidence=list(evidence),
                    correlation_id=corr,
                    timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                ).model_dump(mode="json")

            # 1) verified caller
            try:
                caller = ctx if isinstance(ctx, CallerContext) else CallerContext(**ctx)
                actor = caller.user_id
                corr = caller.correlation_id
            except Exception:
                return finish(code=ErrorCode.UNVERIFIED_CALLER,
                              message="Caller context is missing or invalid.")
            # 2) tool-level RBAC
            if caller.role not in roles:
                return finish(code=ErrorCode.PERMISSION_DENIED,
                              message=f"Role '{caller.role}' may not use {name}.",
                              details={"allowed_roles": list(roles)})
            # 3) input validation
            try:
                args = input_model(**raw)
            except ValidationError as err:
                return finish(code=ErrorCode.VALIDATION_ERROR, message="Invalid input.",
                              details=_validation_details(err))
            except TypeError:
                return finish(code=ErrorCode.VALIDATION_ERROR, message="Invalid input.")
            # 4) run body atomically
            try:
                with db.transaction():
                    out: ToolOutput = fn(db, caller, args)
                return finish(status=out.status, data=out.data, message=out.message,
                              warnings=out.warnings, evidence=out.evidence,
                              action=out.audit_action)
            except ToolError as e:
                return finish(status=e.status, code=e.code, message=e.message, details=e.details)
            except sqlite3.Error:
                log.exception("DB error in %s", name)
                return finish(code=ErrorCode.DB_ERROR,
                              message="A database error occurred. No changes were saved.")
            except Exception:
                log.exception("Unexpected error in %s", name)
                return finish(code=ErrorCode.INTERNAL_ERROR,
                              message="Unexpected error. No changes were saved.")

        wrapper.tool_name = name
        wrapper.roles = roles
        wrapper.agent = agent
        wrapper.write = write
        wrapper.input_schema = input_model.model_json_schema()
        wrapper.output_schema = ToolResult.model_json_schema()
        return wrapper
    return decorator


# ------------------------------------------------------------------ helpers used by many tools
def require_self_or_roles(caller: CallerContext, employee_id: str, roles: tuple, what: str):
    if employee_id != caller.user_id and caller.role not in roles:
        raise ToolError(ErrorCode.PERMISSION_DENIED,
                        f"You may only access your own {what}.")


def get_employee_or_raise(db, employee_id: str, *, active_required: bool = False) -> dict:
    row = db.one("SELECT e.*, d.department_name FROM employees e "
                 "LEFT JOIN departments d ON d.department_id = e.department_id "
                 "WHERE e.employee_id = ?", (employee_id,))
    if not row:
        raise ToolError(ErrorCode.NOT_FOUND, f"Employee {employee_id} not found.")
    row["active"] = bool(row["active"])
    if active_required and not row["active"]:
        raise ToolError(ErrorCode.EMPLOYEE_INACTIVE, f"Employee {employee_id} is inactive.")
    return row


def get_department_or_raise(db, department_id: str) -> dict:
    row = db.one("SELECT * FROM departments WHERE department_id = ?", (department_id,))
    if not row:
        raise ToolError(ErrorCode.NOT_FOUND, f"Department {department_id} not found.")
    return row
