"""python -m smarterp_agents.check_llm   -> tells you whether your key/model in .env really work."""
import sys

from shared.hr_support.hr import CallerContext

from .app import build_app
from .contracts import AgentRequest
from .env import is_placeholder, load_env
from .llm import LLMError, OpenAICompatibleClient, extract_json


def main() -> int:
    for stream in (sys.stdout,):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    env = load_env()
    print(f".env file : {env or 'NOT FOUND (copy .env.example to .env)'}")
    try:
        client = OpenAICompatibleClient.from_env()
    except LLMError as e:
        print(f"[FAIL] {e}")
        return 1
    print(f"model     : {client.model}\nendpoint  : {client.base_url}\napi key   : set ({len(client.api_key)} chars, hidden)")

    print("\n1) Connectivity test ...")
    try:
        out = extract_json(client.complete('Reply with only this JSON: {"ok": true}', "ping"))
        print(f"[ OK ] provider answered: {out}")
    except LLMError as e:
        print(f"[FAIL] {e}")
        return 1

    print("\n2) Agent test (real request through the Orchestrator) ...")
    app = build_app()
    ctx = CallerContext(user_id="EMP-005", role="manager", department_id="DPT-05")
    res = app.orchestrator.handle(AgentRequest(task="show payroll and performance for EMP-002"), ctx)
    print(f"status={res.status}  planner={res.metadata.get('planner')}  tools={res.metadata.get('tools_used')}")
    for w in res.warnings:
        print(f"  ! {w}")
    if (res.data or {}).get("answer"):
        print(f"answer: {res.data['answer']}")
    if res.metadata.get("planner") != "llm":
        print("[FAIL] the LLM was not used for planning - see the warning above.")
        return 1
    print("\n[ OK ] Everything works. Run:  python -m smarterp_agents.chat")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
