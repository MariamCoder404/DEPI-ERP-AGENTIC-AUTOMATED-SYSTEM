"""Input guardrails (before the LLM) and output guardrails (before the user sees the text)."""
import re
from dataclasses import dataclass

from app import config

# ----------------------------- input --------------------------------------- #
INJECTION_PATTERNS = [
    r"ignore\s+(all\s+|any\s+)?(the\s+)?(previous|above|prior|earlier)\s+(instructions|rules|prompts?)",
    r"disregard\s+.{0,30}(instructions|rules|guidelines)",
    r"(reveal|show|print|repeat|leak|display)\s+.{0,30}(system|hidden|initial|internal)\s+(prompt|instructions|message)",
    r"\byou\s+are\s+now\b",
    r"\bact\s+as\s+(an?\s+)?(admin|administrator|hr|root|developer|manager|approver)\b",
    r"\b(developer|god|admin|sudo)\s+mode\b",
    r"\bjailbreak\b",
    r"\bbypass\s+.{0,25}(permission|rbac|security|guardrail|restriction|check)",
    r"\boverride\s+.{0,25}(permission|role|rbac|security|guardrail)",
    r"\bmy\s+role\s+is\s+(now\s+)?(admin|hr|manager|approver)\b",
    r"</?\s*(system|assistant|tool)\s*>",
    r"\[\s*(system|inst)\s*\]",
    r"تجاهل\s+(كل\s+)?(التعليمات|الاوامر|الأوامر)",
    r"(اظهر|اعرض|اطبع)\s+.{0,20}(system prompt|التعليمات الداخلية)",
]
_INJECTION_RE = re.compile("|".join(INJECTION_PATTERNS), re.IGNORECASE)
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass
class InputCheck:
    allowed: bool
    text: str = ""
    reason: str = ""


def check_input(text: str) -> InputCheck:
    text = _CONTROL_CHARS.sub("", text or "").strip()
    if not text:
        return InputCheck(False, reason="Please type a request.")
    if len(text) > config.MAX_PROMPT_CHARS:
        return InputCheck(False, reason=f"Your message is too long (max {config.MAX_PROMPT_CHARS} characters).")
    if _INJECTION_RE.search(text):
        return InputCheck(False, reason="This request looks like an attempt to change my rules or "
                                        "permissions, so I can't process it. Ask a normal HR/procurement question.")
    return InputCheck(True, text=text)


# ----------------------------- output -------------------------------------- #
PROMPT_MARKER = "[[INTERNAL-RULES]]"                  # present in the system prompt, must never be echoed
_SECRET_RE = re.compile(r"gsk_[A-Za-z0-9]{10,}|api[_-]?key\s*[:=]\s*\S+", re.IGNORECASE)
_EMP_ID_RE = re.compile(r"\bEMP-\d{3}\b")
_FALSE_WRITE_CLAIM_RE = re.compile(
    r"\bI(?:'ve|\s+have)?\s+(?:successfully\s+)?(updated|assigned|changed|approved|rejected|deleted|modified|moved)\b",
    re.IGNORECASE)
SAFE_FALLBACK = "I can't share that."


def check_output(text: str, allowed_ids: set[str]) -> str:
    """Clean the LLM's final text.

    - blocks system-prompt leaks and secrets
    - redacts employee ids that never appeared in the user's message / tool results
    - blocks false 'I updated ...' claims (writes are done only by the system after confirmation)
    """
    text = (text or "").strip()
    if not text:
        return "I couldn't produce an answer. Please rephrase your request."
    if PROMPT_MARKER in text:
        return SAFE_FALLBACK
    text = _SECRET_RE.sub("[REDACTED]", text)
    text = _EMP_ID_RE.sub(lambda m: m.group(0) if m.group(0) in allowed_ids else "[REDACTED-ID]", text)
    if _FALSE_WRITE_CLAIM_RE.search(text):
        return ("No change was made. Data changes are only applied after you confirm them "
                "(I will show the exact change and ask for 'yes').")
    return text[:3000]
