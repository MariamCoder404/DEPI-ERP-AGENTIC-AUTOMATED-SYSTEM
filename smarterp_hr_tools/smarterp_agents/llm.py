
"""LLM access for OpenAI-compatible providers (Groq, xAI, OpenRouter, vLLM, etc.).

Configuration:
    LLM_API_KEY       Required
    LLM_MODEL         Required
    LLM_BASE_URL      Defaults to Groq
    LLM_USER_SUFFIX   Optional
    LLM_TIMEOUT       Defaults to 40 seconds

The project .env file takes priority over inherited environment variables
for settings explicitly defined in that file.
"""

import json
import os
import re
import time
from typing import Callable, Optional, Union
from urllib import error, request

from .env import is_placeholder, load_env, parse_env_file
from .guardrails import redact


class LLMError(Exception):
    pass


class LLMUnavailable(LLMError):
    """Network / HTTP / authentication / rate-limit problem."""


class LLMFormatError(LLMError):
    """The model answered, but not with the expected JSON."""


def strip_think(text: str) -> str:
    """Remove Qwen3-style thinking blocks."""
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S | re.I)
    return re.sub(r"<think>.*", "", t, flags=re.S | re.I)


def extract_json(text: str) -> dict:
    """Extract a JSON object from model output."""
    if not isinstance(text, str) or not text.strip():
        raise LLMFormatError("empty model output")

    t = re.sub(r"```(?:json)?", "", strip_think(text)).strip()
    start = t.find("{")

    while start != -1:
        depth, in_str, esc = 0, False, False

        for i in range(start, len(t)):
            c = t[i]

            if in_str:
                if c == "\\" and not esc:
                    esc = True
                else:
                    if c == '"' and not esc:
                        in_str = False
                    esc = False
                continue

            if c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1

                if depth == 0:
                    try:
                        obj = json.loads(t[start:i + 1])
                        if isinstance(obj, dict):
                            return obj
                    except json.JSONDecodeError:
                        pass
                    break

        start = t.find("{", start + 1)

    raise LLMFormatError("no valid JSON object found in model output")


_HTTP_HINTS = {
    400: "bad request - check request parameters",
    401: "invalid or expired API key",
    403: "access forbidden - inspect the provider error details",
    404: "model or URL not found - check LLM_MODEL / LLM_BASE_URL",
    413: "request too large",
    429: "rate limit reached",
}


def _http_message(e: error.HTTPError) -> str:
    """Preserve the provider's actual error message for debugging."""
    try:
        raw = e.read().decode("utf-8", errors="replace").strip()
    except Exception:
        raw = ""

    detail = ""
    error_code = ""

    if raw:
        try:
            payload = json.loads(raw)
            error_data = payload.get("error", payload)

            if isinstance(error_data, dict):
                detail = (
                    error_data.get("message")
                    or error_data.get("detail")
                    or error_data.get("description")
                    or ""
                )
                error_code = error_data.get("code", "")
            else:
                detail = str(error_data)

        except (json.JSONDecodeError, AttributeError):
            detail = raw

    hint = _HTTP_HINTS.get(e.code, "provider request failed")

    message = f"LLM provider returned HTTP {e.code} ({hint})"

    if error_code:
        message += f" | Error code: {error_code}"

    if detail:
        message += f" | Details: {redact(str(detail))[:500]}"

    return message


class OpenAICompatibleClient:

    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: str = "https://api.groq.com/openai/v1",
        timeout: float = 30,
        max_retries: int = 2,
        temperature: float = 0.0,
        max_tokens: int = 2000,
        user_suffix: str = "",
        extra_body: Optional[dict] = None,
        sleep: Optional[Callable[[float], None]] = None,
    ):

        if not api_key or not model:
            raise LLMUnavailable(
                "LLM_API_KEY and LLM_MODEL must be set."
            )

        self.api_key = api_key.strip()
        self.model = model.strip()
        self.base_url = base_url.rstrip("/")

        self.timeout = timeout
        self.max_retries = max_retries
        self.temperature = temperature
        self.max_tokens = max_tokens

        self.user_suffix = user_suffix
        self.extra_body = extra_body or {}
        self._sleep = sleep or time.sleep

    @classmethod
    def from_env(cls, **kw) -> "OpenAICompatibleClient":
        """Load LLM settings, preferring the project's .env file."""

        env_path = load_env()

        # Read the selected .env directly.
        # This avoids accidentally using stale Windows environment values.
        file_config = (
            parse_env_file(env_path)
            if env_path is not None
            else {}
        )

        def setting(name, default=""):
            file_value = file_config.get(name, "").strip()

            if file_value:
                return file_value

            return os.environ.get(name, default).strip()

        # Prefer the explicitly configured project API key.
        key = setting("LLM_API_KEY")

        if is_placeholder(key):
            key = setting("GROQ_API_KEY")

        if is_placeholder(key):
            key = setting("XAI_API_KEY")

        model = setting("LLM_MODEL")

        base_url = setting(
            "LLM_BASE_URL",
            "https://api.groq.com/openai/v1"
        )

        user_suffix = setting("LLM_USER_SUFFIX")

        timeout_value = setting("LLM_TIMEOUT", "40")

        if is_placeholder(key):
            raise LLMUnavailable(
                "LLM_API_KEY is missing or is still a placeholder."
            )

        if is_placeholder(model):
            raise LLMUnavailable(
                "LLM_MODEL is missing or is still a placeholder."
            )

        try:
            timeout = float(timeout_value)
        except (TypeError, ValueError):
            timeout = 40.0

        kw.setdefault("timeout", timeout)

        return cls(
            api_key=key,
            model=model,
            base_url=base_url,
            user_suffix=user_suffix,
            **kw
        )

    def complete(self, system: str, user: str) -> str:
        """Send a chat completion request."""

        user_message = (user + " " + self.user_suffix).strip()

        body = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "messages": [
                {
                    "role": "system",
                    "content": system
                },
                {
                    "role": "user",
                    "content": user_message
                }
            ],
            **self.extra_body
        }

        url = f"{self.base_url}/chat/completions"

        req = request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {self.api_key}"
            },
            method="POST"
        )

        for attempt in range(self.max_retries + 1):

            try:
                with request.urlopen(
                    req,
                    timeout=self.timeout
                ) as resp:

                    payload = json.loads(
                        resp.read().decode("utf-8")
                    )

                content = payload["choices"][0]["message"]["content"]

                if not isinstance(content, str):
                    raise LLMFormatError(
                        "The provider returned non-text message content."
                    )

                return content

            except error.HTTPError as e:

                if (
                    e.code in (429, 500, 502, 503, 504)
                    and attempt < self.max_retries
                ):
                    self._sleep(min(2 ** attempt, 8))
                    continue

                raise LLMUnavailable(
                    _http_message(e)
                ) from None

            except (
                error.URLError,
                TimeoutError,
                OSError
            ) as e:

                if attempt < self.max_retries:
                    self._sleep(min(2 ** attempt, 8))
                    continue

                raise LLMUnavailable(
                    f"LLM provider unreachable or timed out: {type(e).__name__}"
                ) from None

            except (KeyError, IndexError, json.JSONDecodeError):
                raise LLMFormatError(
                    "Unexpected response structure from LLM provider."
                ) from None

        raise LLMUnavailable("LLM provider failed.")


class FakeLLM:
    """Scripted LLM for tests and demonstrations."""

    def __init__(self, responses: Union[list, Callable]):
        self._responses = responses
        self.calls = []

    def complete(self, system: str, user: str) -> str:

        self.calls.append({
            "system": system,
            "user": user
        })

        result = (
            self._responses(system, user)
            if callable(self._responses)
            else self._responses.pop(0)
        )

        if isinstance(result, Exception):
            raise result

        return (
            result
            if isinstance(result, str)
            else json.dumps(result)
        )
