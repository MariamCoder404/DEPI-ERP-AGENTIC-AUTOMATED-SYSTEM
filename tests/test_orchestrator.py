from types import SimpleNamespace

from orchestrator import MasterOrchestrator
from shared.schemas import UserContext


class FakeCompletions:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return next(self.responses)


def _response(content=None, tool_calls=None):
    message = SimpleNamespace(content=content, tool_calls=tool_calls or [])
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _tool_call(call_id, name, arguments):
    return SimpleNamespace(id=call_id, function=SimpleNamespace(name=name, arguments=arguments))


def test_natural_language_can_select_tool_and_return_final_answer():
    # Stub the department executor so this test does not mutate the sample dataset.
    assistant = MasterOrchestrator(client=object())
    assistant._tool_map["get_stock_availability"] = ("inventory", lambda **kwargs: {"status": "success", "sku": kwargs["sku"], "available_quantity": 12})
    assistant.execute = lambda request: SimpleNamespace(success=True, message="ok", data={"sku": request.arguments["sku"], "available_quantity": 12})
    fake = FakeCompletions([
        _response(tool_calls=[_tool_call("call-1", "get_stock_availability", '{"sku":"SKU-001"}')]),
        _response(content="SKU-001 has 12 units available."),
    ])
    assistant.client = SimpleNamespace(chat=SimpleNamespace(completions=fake))

    result = assistant.handle("How many units of SKU-001 are available?", user=UserContext())

    assert result.success is True
    assert "12 units" in result.message
    assert len(fake.calls) == 2
    assert fake.calls[1]["messages"][-1]["role"] == "tool"


def test_write_tool_requires_explicit_confirmation():
    assistant = MasterOrchestrator(client=object())
    assistant._tool_map["create_supplier"] = ("procurement", lambda **kwargs: {})
    assistant.execute = lambda request: SimpleNamespace(success=True, message="created", data={"supplier": request.arguments["supplier_name"]})
    fake = FakeCompletions([
        _response(tool_calls=[_tool_call("call-1", "create_supplier", '{"supplier_name":"Example Ltd","country":"Egypt"}')]),
        _response(content="Supplier created."),
    ])
    assistant.client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
    prompts = []

    result = assistant.handle("Create supplier Example Ltd in Egypt", confirm_callback=lambda prompt: prompts.append(prompt) or True)

    assert result.success is True
    assert prompts and "create_supplier" in prompts[0]


def test_unknown_tool_call_is_reported_to_model_not_executed():
    assistant = MasterOrchestrator(client=object())
    fake = FakeCompletions([
        _response(tool_calls=[_tool_call("call-1", "not_a_real_tool", "{}")]),
        _response(content="I could not complete that operation."),
    ])
    assistant.client = SimpleNamespace(chat=SimpleNamespace(completions=fake))

    result = assistant.handle("Do something", user=UserContext())

    assert result.success is True
    assert fake.calls[1]["messages"][-1]["role"] == "tool"
    assert "unregistered tool" in fake.calls[1]["messages"][-1]["content"]
