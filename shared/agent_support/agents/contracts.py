"""THE SHARED CONTRACT. Every agent (yours, Mariam E.'s, Hossam's, ...) implements BaseAgent and
returns StructuredResult. Agree on this file with the team and don't change it casually."""
from abc import ABC, abstractmethod
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from shared.hr_support.hr.core import CallerContext  # noqa: F401  (re-exported: the verified caller)

Status = Literal["success", "partial", "error", "needs_clarification",
                 "approval_required", "insufficient_evidence"]


class AgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: str = Field(min_length=1, max_length=2000)     # the user's sentence (or the orchestrator's subtask)
    params: dict[str, Any] = Field(default_factory=dict)  # structured extras (e.g. approved_plan, agent)


class StructuredResult(BaseModel):
    agent: str
    status: Status
    message: str = ""
    data: Optional[dict] = None
    error_code: Optional[str] = None
    warnings: list = Field(default_factory=list)
    evidence: list = Field(default_factory=list)          # source record refs / citations
    correlation_id: str
    metadata: dict = Field(default_factory=dict)          # planner used, tools used, routing, stub flag...


class BaseAgent(ABC):
    name: str = ""                 # unique, snake_case: "employee_management", "inventory", ...
    description: str = ""          # one line: what this agent can do (used by routers)
    keywords: tuple = ()           # routing hints (English + Arabic)
    id_prefixes: tuple = ()        # record-id prefixes it owns, e.g. ("EMP-", "LV-")

    @abstractmethod
    def run(self, request: AgentRequest, ctx: CallerContext) -> StructuredResult:
        """Must NEVER raise: return StructuredResult(status="error", ...) instead."""
