"""All structured schemas: tool inputs, tool output envelope, agent response, caller context."""
from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Literal, Optional

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, model_validator

from app import config

# --------------------------------------------------------------------------- #
# Caller context (verified identity - never taken from the LLM or the prompt)
# --------------------------------------------------------------------------- #
Role = Literal["employee", "manager", "approver"]


class CallerContext(BaseModel):
    model_config = ConfigDict(frozen=True)
    employee_id: str
    full_name: str
    role: Role
    department_id: str

    @property
    def is_hr(self) -> bool:
        """HR manager = acts as HR admin (the dataset has no separate admin role)."""
        return self.role == "manager" and self.department_id == config.HR_DEPARTMENT_ID

    @property
    def is_procurement_manager(self) -> bool:
        return self.role == "manager" and self.department_id == config.PROCUREMENT_DEPARTMENT_ID


# --------------------------------------------------------------------------- #
# Tool result envelope (every tool returns this shape - success or failure)
# --------------------------------------------------------------------------- #
class ErrorCode(str, Enum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    NOT_FOUND = "NOT_FOUND"
    INVALID_STATE = "INVALID_STATE"
    CONFLICT = "CONFLICT"
    UNKNOWN_TOOL = "UNKNOWN_TOOL"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class ToolError(BaseModel):
    code: ErrorCode
    message: str


class ToolResult(BaseModel):
    ok: bool
    tool: str
    data: Optional[dict[str, Any]] = None
    error: Optional[ToolError] = None
    verified: Optional[bool] = None      # write tools: True = value was re-read from the file and matches
    dry_run: bool = False
    correlation_id: str = ""


class ToolException(Exception):
    """Raised inside tool handlers; the registry converts it into a ToolResult."""

    def __init__(self, code: ErrorCode, message: str):
        super().__init__(message)
        self.code, self.message = code, message


# --------------------------------------------------------------------------- #
# Agent response (what the agent always returns to the GUI / CLI)
# --------------------------------------------------------------------------- #
class ToolCallRecord(BaseModel):
    tool: str
    ok: bool
    error_code: Optional[str] = None
    verified: Optional[bool] = None


class AgentResponse(BaseModel):
    status: Literal["success", "approval_required", "clarification_needed",
                    "denied", "refused", "cancelled", "error"]
    message: str
    agent: str = config.AGENT_NAME
    correlation_id: str
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    data: Optional[dict[str, Any]] = None


# --------------------------------------------------------------------------- #
# Input models (validation rules). IDs are normalised to upper-case first.
# --------------------------------------------------------------------------- #
def _norm(v: Any) -> Any:
    return v.strip().upper() if isinstance(v, str) else v


EmpId = Annotated[str, BeforeValidator(_norm), StringConstraints(pattern=r"^EMP-\d{3}$")]
DeptId = Annotated[str, BeforeValidator(_norm), StringConstraints(pattern=r"^DPT-\d{2}$")]
SupId = Annotated[str, BeforeValidator(_norm), StringConstraints(pattern=r"^SUP-\d{3}$")]
PoId = Annotated[str, BeforeValidator(_norm), StringConstraints(pattern=r"^PO-\d{3}$")]
Period = Annotated[str, StringConstraints(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]   # e.g. 2026-10

PoStatus = Literal["draft", "pending_approval", "approved", "rejected", "received"]


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @model_validator(mode="before")
    @classmethod
    def _drop_empty(cls, data: Any) -> Any:
        # LLMs often send null / "" for optional params they do not use.
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if v is not None and v != ""}
        return data


class GetEmployeeInput(ToolInput):
    employee_id: Optional[EmpId] = Field(None, description="Employee to look up. Omit for the caller's own record.")
    department_id: Optional[DeptId] = Field(None, description="List employees of this department (managers only).")

    @model_validator(mode="after")
    def _one_of(self):
        if self.employee_id and self.department_id:
            raise ValueError("provide either employee_id or department_id, not both")
        return self


class GetSupplierInput(ToolInput):
    supplier_id: Optional[SupId] = Field(None, description="Supplier id like SUP-001.")
    name: Optional[str] = Field(None, min_length=2, max_length=60, description="Part of the supplier name.")

    @model_validator(mode="after")
    def _one_of(self):
        if not (self.supplier_id or self.name):
            raise ValueError("provide supplier_id or name")
        return self


class GetPurchaseOrderStatusInput(ToolInput):
    po_id: Optional[PoId] = Field(None, description="Purchase order id like PO-001.")
    status: Optional[PoStatus] = Field(None, description="List purchase orders having this status.")
    supplier_id: Optional[SupId] = Field(None, description="List purchase orders of this supplier.")

    @model_validator(mode="after")
    def _one_of(self):
        if not (self.po_id or self.status or self.supplier_id):
            raise ValueError("provide po_id, status or supplier_id")
        return self


class GetPayrollSummaryInput(ToolInput):
    employee_id: Optional[EmpId] = Field(None, description="Employee payroll. Omit for the caller's own payroll.")
    department_id: Optional[DeptId] = Field(None, description="Department payroll TOTALS (managers only).")
    period: Optional[Period] = Field(None, description="Pay period YYYY-MM. Omit for the latest period.")

    @model_validator(mode="after")
    def _one_of(self):
        if self.employee_id and self.department_id:
            raise ValueError("provide either employee_id or department_id, not both")
        return self


class UpdateEmployeeInput(ToolInput):
    employee_id: EmpId
    full_name: Optional[str] = Field(None, min_length=2, max_length=80, pattern=r"^[\w .'\-]+$")
    email: Optional[str] = Field(None, max_length=100, pattern=r"^[\w.+\-]+@[\w\-]+(\.[\w\-]+)+$")
    role: Optional[Role] = None
    active: Optional[bool] = Field(None, description="false = deactivate the employee.")

    @model_validator(mode="after")
    def _has_change(self):
        if all(v is None for v in (self.full_name, self.email, self.role, self.active)):
            raise ValueError("provide at least one field to update (full_name, email, role, active)")
        return self


class AssignDepartmentInput(ToolInput):
    employee_id: EmpId
    department_id: DeptId


class UpdateOrderStatusInput(ToolInput):
    po_id: PoId
    new_status: PoStatus
    reason: Optional[str] = Field(None, max_length=200, description="Required when rejecting.")


class GenerateHrReportInput(ToolInput):
    report_type: Literal["headcount", "attendance", "leave", "payroll", "performance"]
    department_id: Optional[DeptId] = Field(None, description="Limit to one department. Omit for all allowed.")
    period: Optional[Period] = Field(None, description="Only used by payroll report (YYYY-MM).")
