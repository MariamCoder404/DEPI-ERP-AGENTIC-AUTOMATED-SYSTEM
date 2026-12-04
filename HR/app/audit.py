"""Audit log: appends one row per tool call to audit_events.csv (same columns as the dataset)."""
from datetime import datetime

from app import config
from app.storage import CsvStore, _LOCK


class AuditLogger:
    def __init__(self, store: CsvStore):
        self.store = store

    def log(self, correlation_id: str, actor: str, tool: str, action: str, outcome: str) -> None:
        with _LOCK:
            rows = self.store.read("audit_events")
            last = max((int(r["event_id"].split("-")[1]) for r in rows), default=0)
            self.store.append("audit_events", {
                "event_id": f"EVT-{last + 1:03d}",
                "correlation_id": correlation_id,
                "actor": actor,
                "agent": config.AGENT_NAME,
                "tool": tool,
                "action": action[:300],
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "outcome": outcome,          # success | denied | error
            })
