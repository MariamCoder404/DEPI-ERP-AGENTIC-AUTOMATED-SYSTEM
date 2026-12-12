"""Single central workflow entry point for typed and natural-language requests."""
from shared.schemas import ToolRequest, OrchestratorResponse, UserContext
from orchestrator import orchestrator


def run_workflow(
    request: ToolRequest | str,
    user: UserContext | None = None,
    confirm_callback=None,
) -> OrchestratorResponse:
    """Run a request. ``confirm_callback`` is retained for compatibility and ignored."""
    if isinstance(request, str):
        return orchestrator.handle(request, user=user, confirm_callback=confirm_callback)
    if isinstance(request, ToolRequest):
        return orchestrator.execute(request)
    raise TypeError("run_workflow expects a ToolRequest or a natural-language string.")
