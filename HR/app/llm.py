"""Thin Groq wrapper (OpenAI-compatible chat + tool calling). Tests replace it with a fake."""
from dataclasses import dataclass, field

from app import config


@dataclass
class LLMToolCall:
    id: str
    name: str
    arguments: str          # raw JSON string produced by the model


@dataclass
class LLMMessage:
    content: str = ""
    tool_calls: list[LLMToolCall] = field(default_factory=list)


class LLMError(Exception):
    pass


class GroqLLM:
    def __init__(self, api_key: str = config.GROQ_API_KEY, model: str = config.GROQ_MODEL):
        if not api_key:
            raise LLMError("GROQ_API_KEY is missing. Copy .env.example to .env and add your free Groq key.")
        from groq import Groq
        self.client, self.model = Groq(api_key=api_key), model

    def chat(self, messages: list[dict], tools: list[dict]) -> LLMMessage:
        last_error = None
        for _ in range(2):                                  # small models sometimes emit a bad tool call: retry once
            try:
                kwargs = {"model": self.model, "messages": messages, "temperature": 0, "max_tokens": 900}
                if tools:                                   # only send tool params when there are tools
                    kwargs.update(tools=tools, tool_choice="auto")
                resp = self.client.chat.completions.create(**kwargs)
                msg = resp.choices[0].message
                calls = [LLMToolCall(c.id, c.function.name, c.function.arguments or "{}")
                         for c in (msg.tool_calls or [])]
                return LLMMessage(content=msg.content or "", tool_calls=calls)
            except Exception as exc:
                last_error = exc
        # Include the provider's safe status/message so configuration and model errors
        # are diagnosable without dumping request headers or credentials.
        status = getattr(last_error, "status_code", None)
        detail = getattr(last_error, "message", None)
        suffix = f" (HTTP {status})" if status else ""
        if detail:
            detail = str(detail).replace("\\n", " ")[:240]
            suffix += f": {detail}"
        raise LLMError(f"Groq request failed{suffix} [{type(last_error).__name__}]")
