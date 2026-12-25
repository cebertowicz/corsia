"""The app owns the worker's lifetime, and disk priority stays out of writes."""

import ctypes
import fcntl
import os
from pathlib import Path
import signal
import subprocess
import sys
from time import monotonic, sleep

import pytest

from tests.file_cleanup_helpers import WHEN, agent, db, make_file, workspace  # noqa: F401
from tests.test_file_cleanup_night import local, state


def test_worker_exits_after_its_app_is_killed(tmp_path):
    workspace_root, state_root = tmp_path / "workspace", tmp_path / "state"
    workspace_root.mkdir()
    state_root.mkdir()
    gate = tmp_path / "worker.lock"
    helper = Path(__file__).with_name("file_cleanup_worker_process.py")
    with subprocess.Popen(
        [sys.executable, str(helper), "parent", str(gate)],
        env={**os.environ, "CORSIA_WORKSPACE": str(workspace_root), "CORSIA_STATE_DIR": str(state_root)},
        stdin=subprocess.DEVNULL,
    ) as parent:
        try:
            deadline = monotonic() + 60
            ready = gate.with_suffix(".ready")
            while not ready.exists() and parent.poll() is None and monotonic() < deadline:
                sleep(0.01)
            assert ready.exists(), "the cleanup child did not enter its run"
            with gate.open("r") as handle:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                parent.kill()
                deadline = monotonic() + 5
                assert parent.wait(timeout=5) == -signal.SIGKILL
                while True:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        assert monotonic() < deadline, "cleanup survived the app's SIGKILL for 5 seconds"
                        sleep(0.01)
                    else:
                        break
        finally:
            gate.with_suffix(".release").touch()
            if parent.poll() is None:
                parent.kill()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS has a separate disk I/O policy")
def test_worker_lowers_disk_priority_for_walk_and_delete_but_not_writes(db, agent, monkeypatch):
    from core import file_cleanup, file_cleanup_remove
    from infra import agent_pool_child, database
    from jobs import file_cleanup_job, file_cleanup_run

    libc = ctypes.CDLL(None, use_errno=True)

    def read_policy():
        return libc.getiopolicy_np(0, 0), libc.getiopolicy_np(0, 1)

    initial = read_policy()
    assert min(initial) >= 0 and initial != (3, 3)
    path = make_file(agent / "working" / "due.txt")
    now = local(WHEN)
    writes, walks, deletions = [], [], []
    admit = database.write_admission.admit
    walk = file_cleanup.entry_facts
    remove = file_cleanup_remove.remove_at
    run_once = file_cleanup_run.run_once

    def admit_write(connection, scope):
        writes.append((scope, read_policy()))
        return admit(connection, scope)

    def walk_entry(path):
        walks.append(read_policy())
        return walk(path)

    def delete_entry(fd, name):
        deletions.append(read_policy())
        return remove(fd, name)

    monkeypatch.setattr(database.write_admission, "admit", admit_write)
    monkeypatch.setattr(file_cleanup, "entry_facts", walk_entry)
    monkeypatch.setattr(file_cleanup_remove, "remove_at", delete_entry)
    monkeypatch.setattr(agent_pool_child, "lower_priority", lambda: "lowered")
    monkeypatch.setattr(file_cleanup_run, "run_once", lambda _db, **options: run_once(db, now, **options))
    monkeypatch.setattr(sys, "argv", ["file_cleanup_job"])
    try:
        assert file_cleanup_job.main() == 0
        assert not path.exists() and state(db, now)[0] == "ok"
        assert "file_cleanup_record" in {scope for scope, _ in writes}
        assert all(policy == initial for _, policy in writes), writes
        assert walks == deletions == [(initial[0], 3)]
        assert read_policy() == initial
    finally:
        # A regression can change the process policy. Restore the test runner's policy on failure, too.
        for scope, policy in enumerate(initial):
            if read_policy()[scope] != policy:
                assert libc.setiopolicy_np(0, scope, policy) == 0


@pytest.mark.asyncio
async def test_a_worker_that_dies_leaves_its_exit_status_in_the_log(db, tmp_path, monkeypatch):  # noqa: F811
    from loguru import logger

    from jobs import file_cleanup_job

    script = tmp_path / "dies"
    script.write_text("#!/bin/sh\nkill -9 $$\n")
    script.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(script))
    lines = []
    sink = logger.add(lambda message: lines.append(message.record["message"]))
    try:
        await file_cleanup_job._launch(False)
    finally:
        logger.remove(sink)
    assert lines == ["file cleanup worker stopped with exit status -9"]


def test_an_unexpected_failure_is_logged_by_its_type_and_never_its_text():
    from core.file_cleanup_state import failure_category

    assert failure_category(KeyError("/private/name.txt")) == "an unexpected error (KeyError)"
    try:
        raise KeyError("/private/name.txt")
    except KeyError as error:
        line = error.__traceback__.tb_lineno
        assert failure_category(error) == f"an unexpected error (KeyError at test_file_cleanup_worker.py:{line})"
