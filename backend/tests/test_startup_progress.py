"""The startup progress file a slow migration publishes before HTTP answers."""

from __future__ import annotations

import itertools
import json
import os
import re
import sqlite3
import threading

import pytest

import infra.database as database
import infra.startup_progress as startup_progress
from infra.database_migrations import MIGRATIONS, migrate_to_current

# The update shell reads these three fields with this pattern; keep them first.
SHELL_PREFIX = re.compile(r'^\{"schema": 1, "pid": ([0-9]+), "seq": ([0-9]+), "phase": "([a-z_]+)"')


@pytest.fixture(autouse=True)
def stopped():
    startup_progress._state = None
    yield
    startup_progress._state = None


def read(tmp_path) -> dict:
    text = startup_progress.path(tmp_path).read_text()
    assert SHELL_PREFIX.match(text), text
    return json.loads(text)


def test_nothing_publishes_outside_a_startup(tmp_path):
    startup_progress.mark("migrating", done=1, total=2)
    startup_progress.beat()
    startup_progress.fail("boom")
    assert not startup_progress.path(tmp_path).exists()


def test_each_write_advances_seq_under_this_pid(tmp_path):
    startup_progress.begin(tmp_path)
    first = read(tmp_path)
    assert (first["pid"], first["seq"], first["phase"]) == (os.getpid(), 1, "starting")
    startup_progress.mark("migrating", done=0, total=3, from_version=1, to_version=4)
    second = read(tmp_path)
    assert second["seq"] == 2
    assert (second["done"], second["total"], second["from_version"], second["to_version"]) == (0, 3, 1, 4)


def test_beat_is_rate_limited_to_the_heartbeat(tmp_path, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(startup_progress.time, "monotonic", lambda: clock[0])
    startup_progress.begin(tmp_path)
    startup_progress.beat(done=5, total=10)
    assert read(tmp_path)["seq"] == 1
    clock[0] += startup_progress.HEARTBEAT_SECONDS
    startup_progress.beat(done=6, total=10)
    assert (read(tmp_path)["seq"], read(tmp_path)["done"]) == (2, 6)


def test_finish_then_fail_keeps_serving(tmp_path):
    startup_progress.begin(tmp_path)
    startup_progress.finish()
    startup_progress.fail("shutdown")
    assert read(tmp_path)["phase"] == "serving"


def test_fail_publishes_the_reason_once(tmp_path):
    startup_progress.begin(tmp_path)
    startup_progress.fail(RuntimeError("database locked"))
    failed = read(tmp_path)
    assert (failed["phase"], failed["error"]) == ("failed", "database locked")
    startup_progress.mark("recovering")
    assert read(tmp_path)["seq"] == failed["seq"]


def test_an_unwritable_root_never_fails_startup(tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("")
    startup_progress.begin(blocked)
    startup_progress.mark("migrating")
    assert startup_progress._state is None


def test_a_failing_heartbeat_stops_publishing_instead_of_aborting_the_statement(tmp_path, monkeypatch):
    def broken(**_counts):
        raise ValueError("unserializable")

    startup_progress.begin(tmp_path)
    monkeypatch.setattr(startup_progress, "beat", broken)
    conn = sqlite3.connect(":memory:")
    startup_progress.watch(conn)
    assert conn.execute(_COUNT_TO_200K).fetchone()[0] == 200_000
    assert startup_progress._state is None


def test_publishing_reports_the_exception_that_stopped_startup(tmp_path):
    with pytest.raises(RuntimeError):
        with startup_progress.publishing(tmp_path):
            raise RuntimeError("schema 150 is newer than this build")
    failed = read(tmp_path)
    assert (failed["phase"], failed["error"]) == ("failed", "schema 150 is newer than this build")
    assert startup_progress._state is None


def test_recovering_work_on_a_pooled_connection_keeps_seq_moving(tmp_path, monkeypatch):
    """Startup work after the data is open beats too, not only the migration."""
    from infra import database

    monkeypatch.setattr(startup_progress, "HEARTBEAT_SECONDS", 0.0)
    monkeypatch.setattr(startup_progress, "SQLITE_PROGRESS_OPS", 10_000)
    startup_progress.begin(tmp_path / "runtime")
    startup_progress.mark("recovering")
    before = read(tmp_path / "runtime")["seq"]
    conn = database._make_connection(str(tmp_path / "corsia.db"))
    try:
        conn.execute(_COUNT_TO_200K).fetchone()
    finally:
        conn.close()
    after = read(tmp_path / "runtime")
    assert after["phase"] == "recovering"
    assert after["seq"] > before + 1


def test_connections_opened_outside_startup_carry_no_handler(tmp_path):
    from infra import database

    calls = []
    conn = database._make_connection(str(tmp_path / "corsia.db"))
    try:
        startup_progress.begin(tmp_path / "runtime")
        startup_progress.mark("recovering")
        seq = read(tmp_path / "runtime")["seq"]
        conn.execute(_COUNT_TO_200K).fetchone()
        calls.append(read(tmp_path / "runtime")["seq"])
    finally:
        conn.close()
    assert calls == [seq]


def test_beats_from_many_threads_leave_one_whole_file(tmp_path, monkeypatch):
    monkeypatch.setattr(startup_progress, "HEARTBEAT_SECONDS", 0.0)
    startup_progress.begin(tmp_path)

    def hammer():
        for done in range(200):
            startup_progress.beat(done=done, total=200)

    threads = [threading.Thread(target=hammer) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    startup_progress.mark("validating")
    final = read(tmp_path)
    assert final["phase"] == "validating" and final["seq"] > 1
    assert [p.name for p in tmp_path.iterdir()] == [startup_progress.FILE_NAME]


_COUNT_TO_200K = (
    "WITH RECURSIVE n(value) AS (SELECT 1 UNION ALL SELECT value+1 FROM n WHERE value < 200000) "
    "SELECT count(*) FROM n"
)


@pytest.mark.parametrize(("phase", "bytes_per_look"), [("starting", 0), ("recovering", 4096)])
def test_a_commit_with_unchanged_files_never_beats_and_joins_on_error(tmp_path, monkeypatch, phase, bytes_per_look):
    """Neither the observer's timer nor, once other startup work runs, that work's reads make it look healthy."""
    conn = sqlite3.connect(tmp_path / "corsia.db")
    conn.execute("CREATE TABLE kept (x)")
    conn.commit()
    startup_progress.begin(tmp_path / "runtime")
    startup_progress.mark(phase)
    before = read(tmp_path / "runtime")["seq"]
    checked = threading.Event()
    calls = []
    real_stamp = startup_progress._file_stamp

    def stamp(file):
        result = real_stamp(file)
        calls.append(file)
        if len(calls) >= 12:  # baseline plus five observation cycles
            checked.set()
        return result

    monkeypatch.setattr(startup_progress, "_file_stamp", stamp)
    # The real counter is the whole test process's, so each case sets what it answers.
    reads = itertools.count(4096, bytes_per_look)
    monkeypatch.setattr(startup_progress.proc_rusage, "disk_read_bytes", lambda: next(reads))
    monkeypatch.setattr(startup_progress, "FILE_ACTIVITY_SECONDS", 0.001)
    monkeypatch.setattr(startup_progress, "HEARTBEAT_SECONDS", 0.0)
    try:
        with pytest.raises(RuntimeError, match="commit stopped"):
            with startup_progress.database_io(conn):
                assert checked.wait(5), "observer did not run"
                assert read(tmp_path / "runtime")["seq"] == before
                raise RuntimeError("commit stopped")
        assert not any(t.name == "startup-database-io" for t in threading.enumerate())
    finally:
        conn.close()


def test_migration_commit_checkpoint_advances_seq_without_vm_callbacks(tmp_path, monkeypatch):
    """A real WAL autocheckpoint writes the DB while COMMIT makes no VM calls."""
    runtime = tmp_path / "runtime"
    database = tmp_path / "corsia.db"
    poll_seconds = 0.0001
    observer_wait_seconds = 5  # 50,000 poll intervals for the observer to be scheduled.
    commits = []
    commit_before = {}
    observed_change, observer_published = threading.Event(), threading.Event()
    real_stamp, real_beat = startup_progress._file_stamp, startup_progress.beat

    def stamp(file):
        value = real_stamp(file)
        if (threading.current_thread().name == "startup-database-io"
                and file == database and "file" in commit_before and value != commit_before["file"]):
            observed_change.set()
        return value

    def beat(*args, **kwargs):
        real_beat(*args, **kwargs)
        if (threading.current_thread().name == "startup-database-io"
                and observed_change.is_set() and read(runtime)["seq"] > commit_before["seq"]):
            observer_published.set()

    monkeypatch.setattr(startup_progress, "_file_stamp", stamp)
    monkeypatch.setattr(startup_progress, "beat", beat)

    class ObservedCommit(sqlite3.Connection):
        def commit(self):
            if startup_progress._state is None:
                return super().commit()
            before = read(runtime)["seq"]
            commit_before.update(seq=before, file=real_stamp(database))
            vm_calls = []
            self.set_progress_handler(lambda: vm_calls.append(1) or 0, 100_000)
            super().commit()
            after_file = real_stamp(database)
            # SQLite exposes no hook to schedule an observer inside native COMMIT.
            # Hold this call after the real checkpoint so the observer can publish;
            # this proves file-change detection, not publication before COMMIT returns.
            assert observer_published.wait(observer_wait_seconds), "observer did not publish the checkpoint write"
            commits.append((before, read(runtime)["seq"], len(vm_calls), commit_before["file"], after_file))

    conn = sqlite3.connect(tmp_path / "corsia.db", factory=ObservedCommit)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("CREATE TABLE kept (x)")
    conn.execute("PRAGMA user_version=1")
    conn.commit()

    def migrate(connection):
        connection.execute("CREATE TABLE big (x)")
        connection.execute(
            "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<8192) "
            "INSERT INTO big SELECT zeroblob(8192) FROM n"
        )

    monkeypatch.setitem(MIGRATIONS, 1, migrate)
    monkeypatch.setattr(startup_progress, "HEARTBEAT_SECONDS", 0.0)
    # Poll much faster than production for this small, real 64 MiB checkpoint.
    monkeypatch.setattr(startup_progress, "FILE_ACTIVITY_SECONDS", poll_seconds, raising=False)
    try:
        startup_progress.begin(runtime)
        assert migrate_to_current(conn, 2).migrated
    finally:
        startup_progress.finish()
        conn.close()
    assert len(commits) == 1
    before, after, vm_calls, before_file, after_file = commits[0]
    assert after_file != before_file, "COMMIT did not write the database file"
    assert vm_calls == 0
    assert after > before, "checkpoint write produced no observer progress"


def _migrate_through_a_silent_step(tmp_path, monkeypatch, disk_read_bytes) -> list[int]:
    """Run one step that makes no VM callback and changes no file; return ``seq`` around it."""
    runtime, looked = tmp_path / "runtime", threading.Event()
    looks, seqs = [0], []

    def counter():
        looks[0] += 1
        if looks[0] >= 12:
            looked.set()
        return disk_read_bytes(looks[0])

    def silent_step(_conn):
        seqs.append(read(runtime)["seq"])
        looks[0] = 0
        looked.clear()
        assert looked.wait(5), "observer did not run"
        seqs.append(read(runtime)["seq"])

    monkeypatch.setitem(MIGRATIONS, 1, silent_step)
    monkeypatch.setattr(startup_progress.proc_rusage, "disk_read_bytes", counter)
    monkeypatch.setattr(startup_progress, "HEARTBEAT_SECONDS", 0.0)
    monkeypatch.setattr(startup_progress, "FILE_ACTIVITY_SECONDS", 0.001)
    conn = sqlite3.connect(tmp_path / "corsia.db")
    conn.execute("CREATE TABLE kept (x)")
    conn.execute("PRAGMA user_version=1")
    conn.commit()
    try:
        startup_progress.begin(runtime)
        assert migrate_to_current(conn, 2).migrated
    finally:
        startup_progress.finish()
        conn.close()
    return seqs


def test_a_step_that_only_reads_the_disk_keeps_seq_moving(tmp_path, monkeypatch):
    """DROP INDEX is one operation: it reads the whole index, calls nothing and writes nothing yet."""
    before, after = _migrate_through_a_silent_step(tmp_path, monkeypatch, lambda look: look * 4096)
    assert after > before


@pytest.mark.parametrize("reading", [4096, None])
def test_a_step_that_reads_nothing_does_not_beat(tmp_path, monkeypatch, reading):
    """A hung step, or a platform without the counter, is never made to look healthy."""
    before, after = _migrate_through_a_silent_step(tmp_path, monkeypatch, lambda _look: reading)
    assert after == before


def test_a_migration_publishes_backup_steps_and_heartbeats(tmp_path, monkeypatch):
    """A step that works for a long time keeps seq moving, and the counts land."""
    original = dict(MIGRATIONS)
    phases: list[tuple] = []
    beats = [0]
    real_write = startup_progress._write

    def record():
        real_write()
        if startup_progress._state is not None:
            state = startup_progress._state
            phases.append((state["phase"], state["done"], state["total"]))

    def counting_beat():
        beats[0] += 1
        return 0

    monkeypatch.setattr(startup_progress, "_write", record)
    monkeypatch.setattr(startup_progress, "sqlite_beat", counting_beat)
    monkeypatch.setattr(startup_progress, "SQLITE_PROGRESS_OPS", 1_000)

    def slow_step(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE filler (x)")
        conn.execute(
            "INSERT INTO filler SELECT value FROM ("
            "WITH RECURSIVE n(value) AS (SELECT 1 UNION ALL SELECT value+1 FROM n WHERE value < 20000) "
            "SELECT value FROM n)"
        )

    database = tmp_path / "corsia.db"
    conn = sqlite3.connect(database)
    conn.execute("CREATE TABLE kept (x)")
    conn.execute("PRAGMA user_version=1")
    conn.commit()
    try:
        MIGRATIONS.clear()
        MIGRATIONS[1] = slow_step
        MIGRATIONS[2] = lambda c: c.execute("CREATE TABLE second (x)")
        startup_progress.begin(tmp_path / "runtime")
        assert migrate_to_current(conn, 3).migrated
    finally:
        MIGRATIONS.clear()
        MIGRATIONS.update(original)
        conn.close()
    named = [phase for phase, _done, _total in phases]
    assert named[:2] == ["starting", "backing_up"]
    assert ("migrating", 0, 2) in phases and ("migrating", 2, 2) in phases
    assert named[-1] == "validating"
    assert beats[0] > 1


def test_database_init_says_each_steps_seconds():
    steps = database.init_db().split(", ")

    assert [step.split(" ")[0] for step in steps] == [
        "upgrade", "usage_groups", "close", "connections", "observe_rules",
        "github_screen", "subagent_caps", "role_files", "progress",
    ]
    assert all(re.fullmatch(r"[a-z_]+ [0-9]+\.[0-9]s", step) for step in steps), steps
