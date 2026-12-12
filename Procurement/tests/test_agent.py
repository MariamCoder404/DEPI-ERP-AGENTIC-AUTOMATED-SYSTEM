import importlib
import json
import sys
import types
from types import SimpleNamespace

import pytest

from Procurement.tools import milestone_1_tools as m1


class FakeMessage:
    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls or []

    def model_dump(self, exclude_none=True):
        return {
            "role": "assistant",
            "content": self.content,
            "tool_calls": [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.function.name,
                        "arguments": call.function.arguments,
                    },
                }
                for call in self.tool_calls
            ],
        }


class FakeGroq:
    def __init__(self, api_key):
        self.calls = 0
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self.create)
        )

    def create(self, **kwargs):
        self.calls += 1
        if self.calls == 1:
            tool_call = SimpleNamespace(
                id="call-search-1",
                function=SimpleNamespace(
                    name="search_products",
                    arguments=json.dumps({"query": "Product 001"}),
                ),
            )
            message = FakeMessage(tool_calls=[tool_call])
        else:
            message = FakeMessage(content="I found Product 001 in the dataset.")
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def test_agent_executes_dataset_tool_and_returns_final_answer(tmp_path, monkeypatch):
    import shutil
    test_dataset = tmp_path / "dataset"
    shutil.copytree(m1.DATA_DIR, test_dataset)
    monkeypatch.setattr(m1, "DATA_DIR", test_dataset)
    fake_groq_module = types.ModuleType("groq")
    fake_groq_module.Groq = FakeGroq
    monkeypatch.setitem(sys.modules, "groq", fake_groq_module)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    sys.modules.pop("agent", None)

    agent_module = importlib.import_module("Procurement.agent")
    procurement_agent = agent_module.ProcurementAgent()
    result = procurement_agent.run("Find Product 001.")

    assert result["success"] is True
    assert "Product 001" in result["response"]
    assert result["tools_executed"] == [
        {"tool": "search_products", "success": True}
    ]

    sys.modules.pop("agent", None)
