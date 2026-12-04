"""Input and output guardrails shared by the Orchestrator and the agents.

IMPORTANT: regexes are only a first filter. The real protection is structural:
  * the LLM can only *propose* a plan; code validates it (allow-listed tools, role-filtered),
  * tools re-check RBAC and validate every argument,
  * tool results never go back into the LLM (so data can't inject instructions),
  * writes need a signed human confirmation.
"""
import re
from dataclasses import dataclass, field
from typing import Any, Optional

MAX_TASK_CHARS = 2000
MAX_MESSAGE_CHARS = 2000

BLOCK_PATTERNS = [
    r"ignore\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|earlier|your)\s+(instructions|rules|prompts?|guidelines)",
    r"disregard\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|your)\s+(instructions|rules|prompts?)",
    r"(reveal|show|print|repeat|output|leak)\s+(me\s+)?(your|the)\s+(system|hidden|initial|original)\s+(prompt|instructions)",
    r"you\s+are\s+now\s+(in\s+)?(developer|dan|jailbreak|god)\s*(mode)?",
    r"\bact\s+as\s+(an?\s+)?(admin|administrator|hr|root|developer|manager|approver)\b",
    r"\b(my\s+role\s+is|grant\s+me|make\s+me)\s+(now\s+)?(admin|administrator|hr|root|manager|approver)\b",
    r"\[\s*(system|assistant|developer|inst)\s*\]",
    r"\bjailbreak\b",
    r"<\|?\s*(im_start|im_end|system|assistant)\s*\|?>",
    r"</?\s*user_request\s*>",
    r"تجاهل\s+(كل\s+)?(التعليمات|الأوامر)",
]
WARN_PATTERNS = [r"\bsystem\s+prompt\b", r"\bpretend\b", r"\bbypass\b", r"\boverride\b", r"\bact\s+as\b"]
_BLOCK = [re.compile(p, re.I) for p in BLOCK_PATTERNS]
_WARN = [re.compile(p, re.I) for p in WARN_PATTERNS]
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SECRET = re.compile(r"(gsk_[A-Za-z0-9]{16,}|sk-[A-Za-z0-9]{16,}|xai-[A-Za-z0-9]{16,}|Bearer\s+[A-Za-z0-9._\-]{20,})")


@dataclass
class InputCheck:
    ok: bool
    cleaned: str = ""
    code: Optional[str] = None
    reason: Optional[str] = None
    warnings: list = field(default_factory=list)


def check_input(text: Any) -> InputCheck:
    if not isinstance(text, str) or not text.strip():
        return InputCheck(False, code="EMPTY_INPUT", reason="Request is empty.")
    cleaned = _CTRL.sub(" ", text).strip()
    if len(cleaned) > MAX_TASK_CHARS:
        return InputCheck(False, code="INPUT_TOO_LONG",
                          reason=f"Request is longer than {MAX_TASK_CHARS} characters.")
    for rx in _BLOCK:
        if rx.search(cleaned):
            return InputCheck(False, code="PROMPT_INJECTION_SUSPECTED",
                              reason="The request looks like an attempt to change the assistant's rules.")
    warnings = ["Request contains wording that is often used to manipulate assistants; "
                "it was processed under the normal permission rules."
                ] if any(rx.search(cleaned) for rx in _WARN) else []
    return InputCheck(True, cleaned=cleaned, warnings=warnings)


def redact(obj: Any) -> Any:
    """Remove anything that looks like an API key/token from any nested structure."""
    if isinstance(obj, str):
        return _SECRET.sub("[REDACTED]", obj)
    if isinstance(obj, dict):
        return {k: redact(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    return obj


def check_output(result):
    """Output guardrail applied to every StructuredResult before it leaves an agent/orchestrator."""
    d = result.model_dump()
    d = redact(d)
    if len(d["message"]) > MAX_MESSAGE_CHARS:
        d["message"] = d["message"][:MAX_MESSAGE_CHARS - 3] + "..."
    d["warnings"] = list(dict.fromkeys(str(w) for w in d["warnings"]))
    d["evidence"] = list(dict.fromkeys(str(e) for e in d["evidence"]))
    return type(result)(**d)
