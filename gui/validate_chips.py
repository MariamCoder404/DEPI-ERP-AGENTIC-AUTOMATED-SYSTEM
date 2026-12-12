"""Validate every quick-prompt chip against the real backend.

Chips are the UI's promise to the user, so each one must not come back denied.
For each role/dept we run the chip through the deterministic fast-route first
(free), and only fall back to the LLM path when the fast-route has no match.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gui.capabilities import capabilities_for, _CHIPS, _DEPT_CHIPS, _HR_CHIPS
from gui.server import _run_chat, _classify
from shared.schemas import UserContext

CASES = [
    ("EMP-002", "employee", "DPT-02"),
    ("EMP-014", "approver", "DPT-02"),
    ("EMP-025", "manager", "DPT-01"), ("EMP-020", "manager", "DPT-02"),
    ("EMP-015", "manager", "DPT-03"), ("EMP-010", "manager", "DPT-04"),
    ("EMP-005", "manager", "DPT-05"),
]

bad: list[tuple[str, str, str, str]] = []

for eid, role, dept in CASES:
    u = UserContext(employee_id=eid, role=role, department_id=dept)
    caps = capabilities_for(u)
    print(f"\n=== {eid} {role} · {dept} ({caps['scope']}) ===")
    for chip in caps["quick_prompts"]:
        try:
            resp, llm = _run_chat(u, chip)
            status = _classify(resp, llm)
        except Exception as exc:
            status = f"EXC:{type(exc).__name__}"
            resp = None
        mark = "ok " if status == "success" else "!! "
        print(f"  [{mark}{status:11s}] {chip}")
        if status != "success":
            bad.append((role, dept, chip, status))
            if resp is not None:
                print(f"        -> {resp.message[:150]!r}")

print("\n" + "=" * 70)
if bad:
    print(f"CHIPS THAT DO NOT SUCCEED: {len(bad)}")
    for r, d, c, s in bad:
        print(f"   {r:9s} {d}  [{s}]  {c}")
else:
    print("ALL CHIPS SUCCEED")
