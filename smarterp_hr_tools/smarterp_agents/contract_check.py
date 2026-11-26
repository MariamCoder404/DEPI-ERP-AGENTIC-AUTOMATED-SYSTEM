"""Teammates: run this against your real agent BEFORE integrating.
    problems = verify_agent_contract(MyAgent(...), ctx)   ->  [] means you honour the contract."""
from .contracts import AgentRequest, BaseAgent, StructuredResult


def verify_agent_contract(agent: BaseAgent, ctx) -> list:
    problems = []
    if not getattr(agent, "name", ""):
        problems.append("agent.name is empty")
    if not getattr(agent, "description", ""):
        problems.append("agent.description is empty")
    if not isinstance(getattr(agent, "keywords", None), tuple):
        problems.append("agent.keywords must be a tuple")
    probes = [AgentRequest(task="hello"), AgentRequest(task="x" * 1999),
              AgentRequest(task="show me everything", params={"approved_plan": "garbage"})]
    for p in probes:
        try:
            r = agent.run(p, ctx)
        except Exception as e:
            problems.append(f"run() raised {type(e).__name__} (must return a StructuredResult instead)")
            continue
        if not isinstance(r, StructuredResult):
            problems.append("run() did not return a StructuredResult")
        elif r.correlation_id != ctx.correlation_id:
            problems.append("result.correlation_id differs from ctx.correlation_id")
        elif r.agent != agent.name:
            problems.append("result.agent differs from agent.name")
    try:
        r = agent.run(AgentRequest(task="hello"), {"user_id": "bad"})
        if not isinstance(r, StructuredResult) or r.status != "error":
            problems.append("an invalid caller context must produce status='error' (UNVERIFIED_CALLER)")
    except Exception as e:
        problems.append(f"run() raised {type(e).__name__} on an invalid caller context")
    return problems
