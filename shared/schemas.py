from typing import Any, Literal

from pydantic import BaseModel, Field


class UserContext(BaseModel):
    # Empty identity is deliberately unauthenticated; SYSTEM must be explicit.
    employee_id: str = ""
    role: str = "employee"
    department_id: str | None = None


class ToolRequest(BaseModel):
    department: Literal["procurement", "inventory", "hr", "sales", "knowledge_document", "extended"]
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    user: UserContext = Field(default_factory=UserContext)


class ServiceResponse(BaseModel):
    success: bool
    department: str
    tool: str
    data: Any = None
    error: str | None = None


class OrchestratorResponse(BaseModel):
    success: bool
    message: str
    department: str | None = None
    data: Any = None
