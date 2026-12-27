import logging
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

import infra.gc_totals as gc_totals
from infra import database, db_wal_checkpoint, proc_rusage, write_admission, write_lock_window
from infra.db_connection import PooledConnection

NO_CHECKPOINT = " ckpt=0/0.000s/0.000s ckpt_full=0 ckpt_busy=0 ckpt_frames_max=0 wal_max_bytes=0"


@pytest.fixture
def measurement(tmp_path, monkeypatch):
    path = tmp_path / "main.db"
    ticket = write_admission.ticket_for(str(path))
    monkeypatch.setattr(write_admission, "MAIN_TICKET", ticket)
    monkeypatch.setattr(db_wal_checkpoint, "totals", db_wal_checkpoint.CheckpointTotals())
    window = write_lock_window.WriteLockWindow()
    monkeypatch.setattr(write_lock_window, "window", window)
    monkeypatch.setattr(write_admission, "window", window)
    return path, window


def connection(path):
    return sqlite3.connect(str(path), check_same_thread=False)


def test_window_real_transactions_wait_and_reset(measurement, monkeypatch, caplog):
    path, window = measurement
    window._proc_started = proc_rusage.Counters(0, 0, proc_rusage.Scheduling(10.0, 50.0, 2.0))
    reading = proc_rusage.Counters(0, 0, proc_rusage.Scheduling(40.0, 95.5, 3.25))
    monkeypatch.setattr(proc_rusage, "counters", lambda: reading)
    totals = gc_totals.GcTotals()
    totals.count, totals.seconds, totals.longest = 5, 0.75, 0.5
    monkeypatch.setattr(gc_totals, "totals", totals)
    window._gc_started = (2, 0.125)
    clock = SimpleNamespace(now=59.0)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(database, "time", clock)
    monkeypatch.setattr(write_admission, "time", clock)
    monkeypatch.setattr(write_lock_window, "time", clock)
    window._started = 0.0
    queued = threading.Event()
    entered = threading.Event()
    finish = threading.Event()
    monkeypatch.setattr(write_admission, "_wait_bound", lambda: (queued.set(), 30)[1])

    def waiter():
        with connection(path) as db:
            with database.write_transaction(db, scope="waiter"):
                entered.set()
                assert finish.wait(5)

    with caplog.at_level(logging.WARNING), ThreadPoolExecutor(max_workers=1) as executor:
        with connection(path) as db:
            with database.write_transaction(db, scope="holder"):
                future = executor.submit(waiter)
                assert queued.wait(5)
                clock.now = 59.2
            assert not any("SQLite write lock window:" in r.message for r in caplog.records)
            assert entered.wait(5)
            clock.now = 60.4
            finish.set()
            future.result(timeout=5)
        lines = [r.message for r in caplog.records if "SQLite write lock window:" in r.message]
        assert lines == [
            "SQLite write lock window: window_seconds=60.4 writes=2 held_seconds=1.40 "
            "short_held_seconds=0.20 max_held_seconds=1.20 waited_seconds=0.20 "
            "waited_writes=1 max_waited_seconds=0.20 top_scopes=[waiter 1/1.20s; holder 1/0.20s]"
            " proc_cpu_seconds=30.00 proc_core_wait_seconds=15.50 proc_low_class_cpu_seconds=1.25 gc=3/0.625s/0.500s"
            " ckpt=0/0.000s/0.000s ckpt_full=0 ckpt_busy=0 ckpt_frames_max=0 wal_max_bytes=0"
        ]
        assert window.writes == 0 and window.waited == 0
        clock.now = 120.5
        assert sum("SQLite write lock window:" in r.message for r in caplog.records) == 1
        with connection(path) as db:
            with database.write_transaction(db, scope="next"):
                clock.now = 120.7
        lines = [r.message for r in caplog.records if "SQLite write lock window:" in r.message]
        assert len(lines) == 2
        assert "writes=1 held_seconds=0.20" in lines[1]
        assert "waited_seconds=0.00 waited_writes=0" in lines[1]
        # The next window starts where the last one ended, its longest collection included.
        assert lines[1].endswith(" proc_cpu_seconds=0.00 proc_core_wait_seconds=0.00"
                                 " proc_low_class_cpu_seconds=0.00 gc=0/0.000s/0.000s"
                                 " ckpt=0/0.000s/0.000s ckpt_full=0 ckpt_busy=0 ckpt_frames_max=0 wal_max_bytes=0")


def test_window_prints_no_scheduling_field_where_the_platform_has_none(measurement, monkeypatch, caplog):
    _, window = measurement
    monkeypatch.setattr(proc_rusage, "counters", lambda: None)
    window._started -= 61

    with caplog.at_level(logging.WARNING):
        window.hold("sample", 0.0, True)

    [line] = [r.message for r in caplog.records if "SQLite write lock window:" in r.message]
    assert "proc_" not in line
    assert "top_scopes=[sample 1/0.00s] gc=" in line


def test_other_and_memory_databases_are_excluded(measurement, tmp_path, caplog):
    _, window = measurement
    window._started = 0
    with caplog.at_level(logging.WARNING):
        for path in (tmp_path / "other.db", ":memory:"):
            with connection(path) as db:
                with database.write_transaction(db, scope="other"):
                    db.execute("CREATE TABLE t (id INTEGER)")
    assert window.writes == 0 and window.waited == 0
    assert not any("SQLite write lock window:" in r.message for r in caplog.records)


def test_concurrent_real_holds_do_not_lose_counts(measurement):
    path, window = measurement

    def writes(_):
        with connection(path) as db:
            for _ in range(10):
                with database.write_transaction(db, scope="parallel"):
                    db.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER)")

    with ThreadPoolExecutor(max_workers=5) as executor:
        list(executor.map(writes, range(5)))
    assert window.writes == 50
    assert window.scopes["parallel"][0] == 50


@pytest.fixture
def checkpoints(measurement, monkeypatch):
    """A real pooled connection under a fake clock; ``seen`` is (row returned, WAL size) per checkpoint."""
    path, window = measurement
    clock = SimpleNamespace(now=0.0, takes=0.0, fail=False)
    clock.monotonic = lambda: clock.now
    clock.thread_time = lambda: 0.0
    for module in (database, write_admission, write_lock_window, db_wal_checkpoint):
        monkeypatch.setattr(module, "time", clock)
    window._started = 0.0
    seen = []

    class TimedCheckpoint(PooledConnection):
        def execute(self, sql, parameters=(), /):
            if sql != "PRAGMA wal_checkpoint(PASSIVE)":
                return super().execute(sql, parameters)
            if clock.fail:
                raise sqlite3.OperationalError("synthetic checkpoint failure")
            size = path.with_name("main.db-wal").stat().st_size
            row = tuple(super().execute(sql, parameters).fetchone())
            seen.append((row, size))
            clock.now += clock.takes
            return SimpleNamespace(fetchone=lambda: row)

    monkeypatch.setattr(database, "PooledConnection", TimedCheckpoint)
    db = database._make_connection(str(path))
    db.execute("CREATE TABLE payload (value BLOB)")
    db.commit()
    yield db, clock, seen
    db.close()


def _write(db, size):
    with database.write_transaction(db, scope="payload"):
        db.execute("INSERT INTO payload VALUES (?)", (b"x" * size,))


def _minute_line(db, clock, caplog):
    """End the window with a save too small to checkpoint, and return its line."""
    clock.now += 61
    _write(db, 1)
    return [r.message for r in caplog.records if "SQLite write lock window:" in r.message][-1]


def test_completed_checkpoint_is_counted_in_its_own_window_only(checkpoints, caplog):
    db, clock, seen = checkpoints
    clock.takes = 0.25
    with caplog.at_level(logging.WARNING):
        _write(db, 5_000_000)
        line = _minute_line(db, clock, caplog)
        [((busy, frames, moved), size)] = seen
        assert busy == 0 and moved == frames > 0
        assert line.endswith(f" ckpt=1/0.250s/0.250s ckpt_full=1 ckpt_busy=0 ckpt_frames_max={frames} wal_max_bytes={size}")
        assert _minute_line(db, clock, caplog).endswith(NO_CHECKPOINT)


def test_incomplete_checkpoint_is_counted_but_not_as_full(checkpoints, measurement, caplog):
    db, clock, seen = checkpoints
    reader = connection(measurement[0])
    try:
        with caplog.at_level(logging.WARNING):
            clock.takes = 0.5
            _write(db, 5_000_000)
            reader.execute("BEGIN")
            reader.execute("SELECT count(*) FROM payload").fetchone()
            clock.takes = 0.25
            _write(db, 6_000_000)
            line = _minute_line(db, clock, caplog)
        (_, first_size), ((busy, frames, moved), size) = seen[:2]
        # The save that writes the line checkpoints after it: that one belongs to the next window.
        assert len(seen) == 3 and busy == 0 and moved < frames
        assert line.endswith(f" ckpt=2/0.750s/0.500s ckpt_full=1 ckpt_busy=0 ckpt_frames_max={max(frames, seen[0][0][1])}"
                             f" wal_max_bytes={max(size, first_size)}")
    finally:
        reader.close()


def test_checkpoint_that_raises_is_not_counted(checkpoints, caplog):
    db, clock, _ = checkpoints
    clock.fail = True
    with caplog.at_level(logging.WARNING):
        _write(db, 5_000_000)
        assert "SQLite post-commit checkpoint failed" in caplog.text
        clock.fail = False
        assert _minute_line(db, clock, caplog).endswith(NO_CHECKPOINT)


def test_refused_checkpoint_is_not_counted_as_run(checkpoints, measurement, caplog):
    db, clock, seen = checkpoints
    path = measurement[0]
    reader, holder = connection(path), connection(path)
    probe = sqlite3.connect(str(path), timeout=0)
    holder.execute("PRAGMA busy_timeout=30000")
    # A FULL checkpoint that waits on the reader keeps the checkpoint lock until the reader ends.
    full = threading.Thread(target=lambda: holder.execute("PRAGMA wal_checkpoint(FULL)").fetchone())
    try:
        with caplog.at_level(logging.WARNING):
            reader.execute("BEGIN")
            reader.execute("SELECT count(*) FROM payload").fetchone()
            clock.takes = 0.25
            _write(db, 5_000_000)
            full.start()
            for _ in range(1000):  # hang guard; FULL takes the checkpoint lock before the writer lock
                try:
                    probe.execute("BEGIN IMMEDIATE")
                    probe.rollback()
                except sqlite3.OperationalError:
                    break
                threading.Event().wait(0.01)
            else:
                pytest.fail("the other checkpoint never took its locks")
            clock.takes = 5.0
            db.wal_checkpoint.run(db)
            reader.rollback()
            full.join(30)
            assert not full.is_alive()
            line = _minute_line(db, clock, caplog)
        ((_, frames, _), size), (refused, _) = seen[:2]
        assert refused == (1, -1, -1)
        assert line.endswith(f" ckpt=1/0.250s/0.250s ckpt_full=0 ckpt_busy=1 ckpt_frames_max={frames}"
                             f" wal_max_bytes={size}")
    finally:
        reader.close()
        if full.ident is not None:
            full.join(30)
        holder.close()
        probe.close()


def test_busy_row_is_never_counted_as_completed():
    totals = db_wal_checkpoint.CheckpointTotals()
    totals.add(5.0, 900, (1, -1, -1))  # refused
    totals.add(0.25, 200, (1, 7, 7))  # busy with frame counts: it ran, and is not complete
    assert totals.read() == db_wal_checkpoint.CheckpointReading(
        ran=1, seconds=0.25, completed=0, refused=1, longest=0.25, frames_max=7, wal_bytes_max=200)
