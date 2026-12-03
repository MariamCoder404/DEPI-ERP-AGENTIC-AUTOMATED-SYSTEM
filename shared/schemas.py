from typing import Any, Literal
from pydantic import BaseModel, Field
class UserContext(BaseModel): employee_id: str = "SYSTEM"; role: str = "admin"; department_id: str | None = None
class ToolRequest(BaseModel): department: Literal["procurement","inventory","hr","sales","knowledge_document"]; tool: str; arguments: dict[str,Any] = Field(default_factory=dict); user: UserContext = Field(default_factory=UserContext)
class ServiceResponse(BaseModel): success: bool; department: str; tool: str; data: Any = None; error: str | None = None
class OrchestratorResponse(BaseModel): success: bool; message: str; department: str | None = None; data: Any = None
