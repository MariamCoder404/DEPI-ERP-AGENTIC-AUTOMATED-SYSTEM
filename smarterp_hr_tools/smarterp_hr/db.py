"""Thin SQLite wrapper. Swap this class for your team's real DB layer (Postgres/SQLAlchemy);
tools only use: query(), one(), execute(), transaction()."""
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Optional

AUDIT_DDL = """CREATE TABLE IF NOT EXISTS audit_events (
    event_id TEXT, correlation_id TEXT, actor TEXT, agent TEXT, tool TEXT,
    action TEXT, timestamp TEXT, outcome TEXT, details TEXT)"""


class Database:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self._depth = 0

    # ---------- construction ----------
    @classmethod
    def empty(cls) -> "Database":
        return cls(sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False))

    @classmethod
    def from_csv_dir(cls, path) -> "Database":
        import pandas as pd  # only needed to bootstrap from CSVs
        db = cls.empty()
        for csv in sorted(Path(path).glob("*.csv")):
            pd.read_csv(csv).to_sql(csv.stem, db.conn, index=False, if_exists="replace")
        db.conn.execute(AUDIT_DDL)
        cols = [r[1] for r in db.conn.execute("PRAGMA table_info(audit_events)")]
        if "details" not in cols:
            db.conn.execute("ALTER TABLE audit_events ADD COLUMN details TEXT")
        return db

    def clone(self) -> "Database":
        """Fast independent copy (every test gets a fresh DB)."""
        new = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        self.conn.backup(new)
        return Database(new)

    # ---------- access ----------
    def query(self, sql: str, params: Iterable[Any] = ()) -> list:
        return [dict(r) for r in self.conn.execute(sql, tuple(params)).fetchall()]

    def one(self, sql: str, params: Iterable[Any] = ()) -> Optional[dict]:
        r = self.conn.execute(sql, tuple(params)).fetchone()
        return dict(r) if r else None

    def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        return self.conn.execute(sql, tuple(params)).rowcount

    @contextmanager
    def transaction(self):
        """All-or-nothing writes. Any exception => ROLLBACK."""
        if self._depth:
            yield
            return
        self._depth = 1
        self.conn.execute("BEGIN")
        try:
            yield
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        finally:
            self._depth = 0
