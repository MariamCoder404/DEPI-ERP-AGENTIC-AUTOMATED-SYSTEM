"""Tests for M4.3b.2.1 transaction-aware SQLiteAuditSink infrastructure."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import pytest

from abdelrahman.milestone_4.sqlite_audit_sink import (
    AuditPersistenceError,
    SQLiteAuditSink,
)


def _process_worker_write(args: tuple[str, str, int]) -> int:
    db_path_str, corr_id, idx = args
    sink = SQLiteAuditSink(db_path_str)
    with sink.transaction() as conn:
        ev = sink.log_event_in_tx(
            conn,
            correlation_id=corr_id,
            event_type="process_write",
            status="success",
            summary=f"proc {idx}",
        )
        return ev.sequence_no


def test_transaction_commits_and_enforces_foreign_keys_and_no_nesting(tmp_path):
    sink = SQLiteAuditSink(tmp_path / "tx_commit.db")
    with sink.transaction() as conn:
        assert conn.in_transaction is True
        fk_val = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        assert fk_val == 1

        conn.execute("CREATE TABLE IF NOT EXISTS tx_probe (id INTEGER PRIMARY KEY, val TEXT);")
        conn.execute("INSERT INTO tx_probe (val) VALUES (?);", ("committed",))

        with pytest.raises(AuditPersistenceError, match="Nested transactions"):
            with sink.transaction():
                pass

    # Connection is closed after exiting transaction()
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1;")

    verify_conn = sqlite3.connect(str(sink.db_path))
    rows = verify_conn.execute("SELECT val FROM tx_probe;").fetchall()
    verify_conn.close()
    assert rows == [("committed",)]


def test_transaction_rolls_back_all_writes_on_exception(tmp_path):
    sink = SQLiteAuditSink(tmp_path / "tx_rollback.db")
    with sink.transaction() as conn:
        conn.execute("CREATE TABLE tx_items (id INTEGER PRIMARY KEY, name TEXT);")

    with pytest.raises(RuntimeError, match="boom"):
        with sink.transaction() as conn:
            conn.execute("INSERT INTO tx_items (name) VALUES (?);", ("should_rollback",))
            sink.log_event_in_tx(
                conn,
                correlation_id="corr-tx-rb",
                event_type="review_created",
                status="pending_review",
                summary="will roll back",
            )
            raise RuntimeError("boom")

    assert sink.get_trace("corr-tx-rb") == []
    verify_conn = sqlite3.connect(str(sink.db_path))
    rows = verify_conn.execute("SELECT name FROM tx_items;").fetchall()
    verify_conn.close()
    assert rows == []


def test_log_event_in_tx_uses_same_connection_does_not_commit_or_close_or_reopen(tmp_path, monkeypatch):
    sink = SQLiteAuditSink(tmp_path / "tx_same_conn.db")
    with sink.transaction() as conn:
        with monkeypatch.context() as mp:
            # Ensure log_event_in_tx cannot open a second connection
            mp.setattr(
                sink,
                "_connect",
                lambda: (_ for _ in ()).throw(AssertionError("Must not open a second connection")),
            )
            ev1 = sink.log_event_in_tx(
                conn,
                correlation_id="corr-same-1",
                event_type="review_created",
                status="pending_review",
                summary="first",
            )
            ev2 = sink.log_event_in_tx(
                conn,
                correlation_id="corr-same-1",
                event_type="review_approved",
                status="approved",
                parent_event_id=ev1.event_id,
                summary="second",
            )
            # Connection is still open and in the same uncommitted transaction
            assert conn.in_transaction is True
            assert ev1.sequence_no == 1
            assert ev2.sequence_no == 2
            assert ev2.parent_event_id == ev1.event_id

    trace = sink.get_trace("corr-same-1")
    assert [e.sequence_no for e in trace] == [1, 2]


def test_log_event_in_tx_rejects_inactive_closed_foreign_and_other_sink_connections(tmp_path):
    db_file = tmp_path / "tx_reject.db"
    sink = SQLiteAuditSink(db_file)
    other_sink = SQLiteAuditSink(db_file)
    different_db_conn = sqlite3.connect(str(tmp_path / "other.db"), isolation_level=None)
    different_db_conn.execute("BEGIN IMMEDIATE")

    # 1. Foreign connection from a different database with active transaction
    try:
        with pytest.raises(AuditPersistenceError, match="not owned"):
            sink.log_event_in_tx(
                different_db_conn,
                correlation_id="corr-foreign",
                event_type="test",
                status="success",
            )
    finally:
        different_db_conn.execute("ROLLBACK")
        different_db_conn.close()

    # 2. Connection from a different SQLiteAuditSink instance on the same DB
    with other_sink.transaction() as other_conn:
        with pytest.raises(AuditPersistenceError, match="not owned"):
            sink.log_event_in_tx(
                other_conn,
                correlation_id="corr-other-sink",
                event_type="test",
                status="success",
            )

    # 3. Manually opened active transaction on the same DB file
    raw_conn = sqlite3.connect(str(db_file), isolation_level=None)
    try:
        raw_conn.execute("BEGIN IMMEDIATE")
        assert raw_conn.in_transaction is True
        with pytest.raises(AuditPersistenceError, match="not owned"):
            sink.log_event_in_tx(
                raw_conn,
                correlation_id="corr-manual-tx",
                event_type="test",
                status="success",
            )
        raw_conn.execute("ROLLBACK")
    finally:
        raw_conn.close()

    # 4. Closed connection
    with pytest.raises(AuditPersistenceError, match="not owned"):
        sink.log_event_in_tx(
            raw_conn,
            correlation_id="corr-closed",
            event_type="test",
            status="success",
        )


def test_lock_is_released_after_exceptions_including_commit_failure(tmp_path, monkeypatch):
    sink = SQLiteAuditSink(tmp_path / "tx_lock_release.db")

    # Exception during yield
    with pytest.raises(RuntimeError):
        with sink.transaction():
            raise RuntimeError("mid-tx error")
    assert sink._lock.locked() is False

    # Exception during COMMIT (simulated via _connect returning a wrapper or sqlite3 error)
    class _FailCommitConn(sqlite3.Connection):
        def execute(self, sql, parameters=()):  # type: ignore[override]
            if str(sql).strip().upper() == "COMMIT":
                raise sqlite3.OperationalError("simulated commit failure")
            return super().execute(sql, parameters)

    orig_connect = sink._connect

    def _fail_commit_connect():
        c = sqlite3.connect(
            str(sink.db_path),
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
            factory=_FailCommitConn,
        )
        c.row_factory = sqlite3.Row
        return c

    monkeypatch.setattr(sink, "_connect", _fail_commit_connect)
    with pytest.raises(AuditPersistenceError, match="simulated commit failure"):
        with sink.transaction() as conn:
            sink.log_event_in_tx(
                conn,
                correlation_id="corr-commit-fail",
                event_type="test",
                status="success",
            )
    assert sink._lock.locked() is False
    assert sink._active_tx_conn is None
    assert sink._active_tx_thread_id is None

    # Subsequent normal transaction succeeds without deadlock
    monkeypatch.setattr(sink, "_connect", orig_connect)
    ev = sink.log_event(
        correlation_id="corr-after-fail",
        event_type="test",
        status="success",
    )
    assert ev.sequence_no == 1


def test_multiple_sink_instances_concurrent_writes_produce_unique_sequences(tmp_path):
    db_file = tmp_path / "tx_multi_sink.db"
    SQLiteAuditSink(db_file)  # initialize schema once

    def _write_via_new_sink(idx: int) -> int:
        s = SQLiteAuditSink(db_file)
        with s.transaction() as conn:
            ev = s.log_event_in_tx(
                conn,
                correlation_id="corr-multi-sink",
                event_type="multi_sink_write",
                status="success",
                summary=f"sink {idx}",
            )
            return ev.sequence_no

    with ThreadPoolExecutor(max_workers=6) as pool:
        seqs = list(pool.map(_write_via_new_sink, range(24)))

    assert sorted(seqs) == list(range(1, 25))


def test_multiprocess_concurrent_writes_produce_unique_sequences(tmp_path):
    db_file = tmp_path / "tx_multiprocess.db"
    sink = SQLiteAuditSink(db_file)
    corr_id = "corr-multiproc"
    tasks = [(str(db_file), corr_id, idx) for idx in range(16)]

    with ProcessPoolExecutor(max_workers=4) as pool:
        seqs = list(pool.map(_process_worker_write, tasks))

    assert sorted(seqs) == list(range(1, 17))
    trace = sink.get_trace(corr_id)
    assert [e.sequence_no for e in trace] == list(range(1, 17))


def test_concurrent_writers_in_tx_do_not_duplicate_sequence_numbers(tmp_path):
    sink = SQLiteAuditSink(tmp_path / "tx_concurrent.db")

    def _write(idx: int) -> int:
        with sink.transaction() as conn:
            ev = sink.log_event_in_tx(
                conn,
                correlation_id="corr-shared-concurrent",
                event_type="review_corrected",
                status="corrected",
                summary=f"step {idx}",
            )
            return ev.sequence_no

    with ThreadPoolExecutor(max_workers=8) as pool:
        seqs = list(pool.map(_write, range(30)))

    assert sorted(seqs) == list(range(1, 31))
    trace = sink.get_trace("corr-shared-concurrent")
    assert [e.sequence_no for e in trace] == list(range(1, 31))


def test_audit_insertion_failure_rolls_back_enclosing_transaction(tmp_path):
    sink = SQLiteAuditSink(tmp_path / "tx_audit_fail.db")
    with sink.transaction() as conn:
        conn.execute("CREATE TABLE business_rows (id INTEGER PRIMARY KEY, label TEXT);")

    # Force a UNIQUE constraint failure inside log_event_in_tx by passing unserializable/failing constraint
    # or dropping audit_events inside a savepoint/trigger; easiest deterministic way: trigger on audit_events
    with sink.transaction() as conn:
        conn.execute(
            """
            CREATE TRIGGER fail_audit_insert
            BEFORE INSERT ON audit_events
            WHEN NEW.event_type = 'force_fail'
            BEGIN
                SELECT RAISE(ABORT, 'forced audit failure');
            END;
            """
        )

    with pytest.raises(AuditPersistenceError, match="forced audit failure"):
        with sink.transaction() as conn:
            conn.execute("INSERT INTO business_rows (label) VALUES (?);", ("must_rollback",))
            sink.log_event_in_tx(
                conn,
                correlation_id="corr-fail-tx",
                event_type="force_fail",
                status="error",
                summary="trigger abort",
            )

    verify_conn = sqlite3.connect(str(sink.db_path))
    rows = verify_conn.execute("SELECT label FROM business_rows;").fetchall()
    verify_conn.close()
    assert rows == []
    assert sink.get_trace("corr-fail-tx") == []
