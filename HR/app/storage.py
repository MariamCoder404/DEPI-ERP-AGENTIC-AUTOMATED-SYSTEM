"""Minimal CSV storage: thread-safe reads/writes, atomic file replace, read-back."""
import csv
import os
import tempfile
import threading
from pathlib import Path

_LOCK = threading.RLock()


class CsvStore:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)

    def _path(self, table: str) -> Path:
        return self.data_dir / f"{table}.csv"

    def read(self, table: str) -> list[dict]:
        with _LOCK, open(self._path(table), newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def _fieldnames(self, table: str) -> list[str]:
        with open(self._path(table), newline="", encoding="utf-8") as f:
            return next(csv.reader(f))

    def _write_all(self, table: str, rows: list[dict]) -> None:
        fields = self._fieldnames(table)
        fd, tmp = tempfile.mkstemp(dir=self.data_dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
            os.replace(tmp, self._path(table))  # atomic: file is never half-written
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def find(self, table: str, key_col: str, key: str) -> dict | None:
        return next((r for r in self.read(table) if r[key_col] == key), None)

    def update_row(self, table: str, key_col: str, key: str, updates: dict) -> dict | None:
        """Update one row and return the row re-read from disk (used for verification)."""
        with _LOCK:
            rows = self.read(table)
            hit = False
            for row in rows:
                if row[key_col] == key:
                    row.update({k: str(v) for k, v in updates.items()})
                    hit = True
            if not hit:
                return None
            self._write_all(table, rows)
            return self.find(table, key_col, key)

    def append(self, table: str, row: dict) -> None:
        with _LOCK:
            rows = self.read(table)
            rows.append({k: str(v) for k, v in row.items()})
            self._write_all(table, rows)
