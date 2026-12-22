from __future__ import annotations

import asyncio
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from infra import database, db_hold_spans, proc_rusage


class Clock:
    now = 0.0

    def monotonic(self):
        return self.now

    def thread_time(self):
        return self.now / 2


def test_spans_nested_hold_and_empty_hold(tmp_path, caplog, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(database, "time", clock)
    monkeypatch.setattr(database, "thread_time", clock.thread_time)
    monkeypatch.setattr(db_hold_spans, "time", clock)
    monkeypatch.setattr(database, "WRITE_TRANSACTION_SLOW_SECONDS", 0.01)
    db = sqlite3.connect(tmp_path / "spans.db")
    try:
        with database.write_transaction(db, scope="empty"):
            clock.now = 1
        with database.write_transaction(db, scope="outer"):
            with db_hold_spans.span("digest"):
                clock.now = 2
                with database.write_transaction(db, scope="inner"):
                    with db_hold_spans.span("status"):
                        clock.now = 3
                with db_hold_spans.span("status"):
                    clock.now = 4
        lines = [r.getMessage() for r in caplog.records if "SQLite write transaction held" in r.getMessage()]
        assert len(lines) == 2
        assert "scope=empty held=1.000s spans=commit:1/0.000s callers=" in lines[0]
        assert "held_cpu=0.500s" in lines[0]
        assert "scope=outer held=3.000s spans=commit:1/0.000s,digest:1/3.000s,status:2/2.000s callers=" in lines[1]
    finally:
        db.close()


def test_liveness_span_includes_child(tmp_path, caplog, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(database, "time", clock)
    monkeypatch.setattr(database, "thread_time", clock.thread_time)
    monkeypatch.setattr(db_hold_spans, "time", clock)
    monkeypatch.setattr(database, "WRITE_TRANSACTION_SLOW_SECONDS", 0.01)
    db = sqlite3.connect(tmp_path / "liveness.db")
    try:
        with database.write_transaction(db, scope="turn"):
            with db_hold_spans.span("liveness"):
                clock.now = 1
                with db_hold_spans.span("harvest"):
                    clock.now = 3
                clock.now = 4
        line = next(r.getMessage() for r in caplog.records if "scope=turn" in r.getMessage())
        assert "harvest:1/2.000s" in line
        assert "liveness:1/4.000s" in line
    finally:
        db.close()


def test_foreign_thread_does_not_report_cpu(caplog, monkeypatch):
    monkeypatch.setattr(database, "WRITE_TRANSACTION_SLOW_SECONDS", 0)
    owner = threading.get_ident()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(database._finish_write_hold, "foreign", 0.0, None, {}, owner, 0.0).result()
    line = next(r.getMessage() for r in caplog.records if "scope=foreign" in r.getMessage())
    assert "same_thread=0" in line
    assert "held_cpu=" not in line


def test_rollback_drops_accumulator_and_outside_span_is_noop(tmp_path, caplog, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(database, "time", clock)
    monkeypatch.setattr(database, "thread_time", clock.thread_time)
    monkeypatch.setattr(db_hold_spans, "time", clock)
    monkeypatch.setattr(database, "WRITE_TRANSACTION_SLOW_SECONDS", 0.01)
    db = sqlite3.connect(tmp_path / "rollback.db")
    try:
        with pytest.raises(ValueError):
            with database.write_transaction(db, scope="rollback"):
                with db_hold_spans.span("digest"):
                    clock.now = 1
                raise ValueError("rollback")
        with db_hold_spans.span("outside"):
            clock.now = 2
        with database.write_transaction(db, scope="next_hold"):
            clock.now = 3
        lines = [r.getMessage() for r in caplog.records if "SQLite write transaction held" in r.getMessage()]
        assert "spans=digest:1/1.000s" in lines[0]
        assert "spans=commit:1/0.000s callers=" in lines[1]
    finally:
        db.close()


def test_executor_and_to_thread_do_not_inherit_hold(tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(database, "WRITE_TRANSACTION_SLOW_SECONDS", 0)
    db = sqlite3.connect(tmp_path / "threads.db")

    def worker():
        with db_hold_spans.span("foreign"):
            pass

    async def run():
        await asyncio.to_thread(worker)
        loop = asyncio.get_running_loop()
        with ThreadPoolExecutor(max_workers=1) as pool:
            await loop.run_in_executor(pool, worker)

    try:
        with database.write_transaction(db, scope="owner"):
            asyncio.run(run())
        line = next(r.getMessage() for r in caplog.records if "scope=owner" in r.getMessage())
        assert "spans=commit:1/" in line
        assert "foreign" not in line
    finally:
        db.close()


def test_slow_hold_reports_process_cpu_and_page_ins_after_held_cpu(tmp_path, caplog, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(database, "time", clock)
    monkeypatch.setattr(database, "thread_time", clock.thread_time)
    monkeypatch.setattr(db_hold_spans, "time", clock)
    monkeypatch.setattr(database, "WRITE_TRANSACTION_SLOW_SECONDS", 0.01)
    readings = iter([
        SimpleNamespace(ru_utime=10.0, ru_stime=2.0, ru_majflt=100, ru_inblock=40, ru_oublock=9),
        SimpleNamespace(ru_utime=11.25, ru_stime=2.5, ru_majflt=107, ru_inblock=52, ru_oublock=30),
    ])
    monkeypatch.setattr(db_hold_spans.resource, "getrusage", lambda _who: next(readings))
    proc_readings = iter([(1_000, 4_096), (1_033, 4_096 + 70 * 1024)])
    monkeypatch.setattr(proc_rusage, "snapshot", lambda: next(proc_readings))
    db = sqlite3.connect(tmp_path / "usage.db")
    try:
        with database.write_transaction(db, scope="usage"):
            clock.now = 2
        line = next(r.getMessage() for r in caplog.records if "scope=usage" in r.getMessage())
        assert line.startswith("SQLite write transaction held: scope=usage held=2.000s spans=commit:1/0.000s callers=")
        assert line.endswith(" held_cpu=1.000s proc_cpu=1.750s majflt=7 inblock=12 oublock=21"
                             " proc_pageins=33 proc_disk_read_kb=70")
    finally:
        db.close()


def test_slow_commit_is_named_in_the_hold(tmp_path, caplog, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(database, "time", clock)
    monkeypatch.setattr(database, "thread_time", clock.thread_time)
    monkeypatch.setattr(db_hold_spans, "time", clock)
    monkeypatch.setattr(database, "WRITE_TRANSACTION_SLOW_SECONDS", 0.01)
    db = sqlite3.connect(tmp_path / "commit.db")

    class SlowCommit:
        def __init__(self, connection):
            self._connection = connection

        def __getattr__(self, name):
            return getattr(self._connection, name)

        def commit(self):
            clock.now += 5
            self._connection.commit()

    try:
        with database.write_transaction(SlowCommit(db), scope="slow_commit"):
            clock.now = 1
        line = next(r.getMessage() for r in caplog.records if "scope=slow_commit" in r.getMessage())
        assert "scope=slow_commit held=6.000s spans=commit:1/5.000s callers=" in line
    finally:
        db.close()


def test_slow_hold_reports_device_disk_reads_when_the_counter_answers(tmp_path, caplog, monkeypatch):
    """A hold with no CPU has to say whether it waited on the device.

    ``inblock`` comes from ``getrusage``, which on the Mac that runs production stayed
    at zero through a real 256 MiB read off the device: there the same read moved
    ``proc_disk_read_kb`` by the file's whole 262144 KB while ``ru_inblock`` read 0.
    So ``inblock=0 oublock=0`` is not evidence of no disk wait, and the warning carries
    the device figure whenever the counter answers, and no field when it does not.

    The counter answers on macOS only and the Linux L1 job runs this file, so the
    answering case is stood in for here: the field is proved on every platform, not
    only on the one whose kernel keeps it. No wall-clock budget is used; the fake Clock
    moves time, so nothing in this test waits.
    """
    clock = Clock()
    monkeypatch.setattr(database, "time", clock)
    monkeypatch.setattr(database, "thread_time", clock.thread_time)
    monkeypatch.setattr(db_hold_spans, "time", clock)
    monkeypatch.setattr(database, "WRITE_TRANSACTION_SLOW_SECONDS", 0.01)
    # No CPU and no block I/O: the shape the Dec 20 holds had, where the only figure
    # left to read is the one this change adds.
    monkeypatch.setattr(db_hold_spans.resource, "getrusage", lambda _who: SimpleNamespace(
        ru_utime=1.0, ru_stime=0.5, ru_majflt=0, ru_inblock=0, ru_oublock=0))
    db = sqlite3.connect(tmp_path / "disk_read.db")

    def counter(*readings):
        """A snapshot that answers with these readings in order, then runs out."""
        remaining = iter(readings)
        return lambda: next(remaining)

    cases = (
        ("answered", counter((1_000, 4_096), (1_033, 4_096 + 256 * 1024 * 1024)),
         " proc_pageins=33 proc_disk_read_kb=262144"),
        ("silent", lambda: None, ""),
    )
    try:
        for scope, readings, expected in cases:
            monkeypatch.setattr(proc_rusage, "snapshot", readings)
            clock.now = 0
            with database.write_transaction(db, scope=scope):
                clock.now = 4
            line = next(r.getMessage() for r in caplog.records if f"scope={scope} " in r.getMessage())
            assert line.endswith("held_cpu=2.000s proc_cpu=0.000s majflt=0 inblock=0 oublock=0" + expected), line
        answered = next(r.getMessage() for r in caplog.records if "scope=answered " in r.getMessage())
        silent = next(r.getMessage() for r in caplog.records if "scope=silent " in r.getMessage())
        assert "proc_disk_read_kb=262144" in answered
        assert "proc_disk_read_kb=" not in silent
    finally:
        db.close()
