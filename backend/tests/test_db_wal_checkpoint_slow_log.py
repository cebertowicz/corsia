"""A slow post-commit checkpoint logs one WARNING naming its time, thread and WAL; a fast one logs nothing."""
from __future__ import annotations

import logging
import sqlite3

from infra import db_wal_checkpoint
from infra.db_wal_checkpoint import WalCheckpoint


def _grown_wal(tmp_path) -> tuple[sqlite3.Connection, WalCheckpoint]:
    connection = sqlite3.connect(tmp_path / "main.db", isolation_level=None)
    connection.execute("PRAGMA journal_mode=WAL")
    checkpoint = WalCheckpoint.configure(connection)
    connection.execute("CREATE TABLE t (v BLOB)")
    rows = checkpoint.threshold_bytes // 4000 + 50  # past the size gate, page by page
    connection.execute("BEGIN")
    connection.executemany("INSERT INTO t VALUES (?)", ((b"x" * 4000,) for _ in range(rows)))
    connection.execute("COMMIT")
    assert checkpoint.wal_path is not None and checkpoint.wal_path.stat().st_size > checkpoint.threshold_bytes
    return connection, checkpoint


def _slow_records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage().startswith("SQLite post-commit checkpoint slow")]


def test_checkpoint_over_the_bar_logs_one_warning(tmp_path, monkeypatch, caplog):
    connection, checkpoint = _grown_wal(tmp_path)
    monkeypatch.setattr(db_wal_checkpoint, "CHECKPOINT_SLOW_SECONDS", 0.0)  # every run counts as slow
    with caplog.at_level(logging.WARNING, logger=db_wal_checkpoint.__name__):
        checkpoint.run(connection)
    records = _slow_records(caplog)
    assert len(records) == 1
    message = records[0].getMessage()
    assert records[0].levelno == logging.WARNING
    for field in ("took=", "thread=", "thread_cpu=", "wal_bytes=", "busy=0", "wal_frames=", "checkpointed=",
                  "proc_cpu=", "majflt="):
        assert field in message
    connection.close()


def test_checkpoint_under_the_bar_logs_nothing(tmp_path, monkeypatch, caplog):
    connection, checkpoint = _grown_wal(tmp_path)
    monkeypatch.setattr(db_wal_checkpoint, "CHECKPOINT_SLOW_SECONDS", float("inf"))
    with caplog.at_level(logging.WARNING, logger=db_wal_checkpoint.__name__):
        checkpoint.run(connection)
    assert _slow_records(caplog) == []
    connection.close()


def test_wal_under_the_size_gate_runs_no_checkpoint_and_logs_nothing(tmp_path, monkeypatch, caplog):
    connection = sqlite3.connect(tmp_path / "small.db", isolation_level=None)
    connection.execute("PRAGMA journal_mode=WAL")
    checkpoint = WalCheckpoint.configure(connection)
    connection.execute("CREATE TABLE t (v INTEGER)")
    monkeypatch.setattr(db_wal_checkpoint, "CHECKPOINT_SLOW_SECONDS", 0.0)
    with caplog.at_level(logging.WARNING, logger=db_wal_checkpoint.__name__):
        checkpoint.run(connection)
    assert _slow_records(caplog) == []
    connection.close()
