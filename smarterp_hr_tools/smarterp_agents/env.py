"""Tiny .env loader (no extra dependency). Real environment variables always win over the file."""
import os
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDERS = {"", "paste_your_key_here", "your_api_key_here", "your_key_here", "changeme"}


def is_placeholder(value: Optional[str]) -> bool:
    v = (value or "").strip().strip("\"'").lower()
    return v in PLACEHOLDERS or v.startswith("paste")


def parse_env_file(path) -> dict:
    """KEY=VALUE lines. Supports comments, blank lines, `export KEY=...`, quotes, UTF-8 BOM, trailing ` # comment`."""
    out = {}
    for raw in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.lower().startswith("export "):
            line = line[7:].lstrip()
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip()
        if not key:
            continue
        if val[:1] in ("'", '"') and val.count(val[0]) >= 2:
            q = val[0]
            val = val[1:val.index(q, 1)]
        else:
            val = val.split(" #", 1)[0].strip()
        out[key] = val
    return out


def load_env(path=None, override: bool = False) -> Optional[Path]:
    """Load the first .env found (given path, else ./.env, else <project>/.env). Returns the path used or None.
    Set SMARTERP_NO_DOTENV=1 to disable (used by the tests)."""
    if os.environ.get("SMARTERP_NO_DOTENV") == "1":
        return None
    candidates = [Path(path)] if path else [Path.cwd() / ".env", PROJECT_ROOT / ".env"]
    for p in candidates:
        if p.is_file():
            for k, v in parse_env_file(p).items():
                if override or not os.environ.get(k):       # never clobber a real env var
                    os.environ[k] = v
            return p
    return None
