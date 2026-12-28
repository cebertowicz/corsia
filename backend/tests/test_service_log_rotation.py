"""The installed service's service.log rotation: cap, oversized start, follow, no-op, dumps.

Every test runs on tmp paths only and restores fd 1 and fd 2 afterwards; nothing here touches
~/Library/Logs or any real state.
"""

from __future__ import annotations

import faulthandler
import io
import os
import sys
from pathlib import Path

import pytest

from infra import service_log_rotation
from infra.log_locals import _stderr_sink

CAP = 4096


@pytest.fixture
def restore_fds():
    """Give the test fd 1, fd 2 and the Python stream objects back, always."""
    saved_fds = (os.dup(1), os.dup(2))
    saved_streams = (sys.stdout, sys.stderr)
    service_log_rotation._state = None
    yield
    sys.stdout.flush()
    sys.stderr.flush()
    os.dup2(saved_fds[0], 1)
    os.dup2(saved_fds[1], 2)
    os.close(saved_fds[0])
    os.close(saved_fds[1])
    sys.stdout, sys.stderr = saved_streams
    service_log_rotation._state = None


def _point_fds_at(path: Path) -> int:
    """Make fd 1, fd 2 and the Python streams the file at ``path``, as the service launcher does.

    pytest swaps ``sys.stderr`` for its own capture object; the rotation module writes through
    ``sys.stderr`` the way the server does, so the test gives it a stream on the redirected fd.
    """
    fd = os.open(path, os.O_RDWR | os.O_APPEND)  # append, as the launcher's redirect gives
    os.dup2(fd, 1)
    os.dup2(fd, 2)
    # The streams sit on the fd numbers themselves (not extra dups), as the server's are, so a
    # rotation's dup2 onto fd 1 and 2 re-points them too.
    sys.stdout = os.fdopen(1, "w", encoding="utf-8", closefd=False)
    sys.stderr = os.fdopen(2, "w", encoding="utf-8", closefd=False)
    return fd


def _force_check(state) -> None:
    state.last_check = 0.0
    service_log_rotation.check()


def test_rotates_at_cap(restore_fds, tmp_path: Path) -> None:
    log = tmp_path / "service.log"
    log.write_text("".join(f"line {i}\n" for i in range(200)))
    source = _point_fds_at(log)

    state = service_log_rotation.startup(log, cap=CAP)
    assert state is not None  # fd 2 is the service log: adopted, not rotated yet
    # Cross the cap exactly, so the previous file is not oversized and is kept whole; the
    # oversized rewrite has its own test.
    os.write(2, b"x" * (CAP - len(log.read_bytes())))

    _force_check(state)

    previous = tmp_path / "service.log.1"
    assert previous.read_text().startswith("line 0\n")
    assert "line 199" in previous.read_text()
    current = log.read_text()
    assert "line 0" not in current
    assert "previous lines are in service.log.1" in current
    assert f"pid {os.getpid()}" in current
    assert f"python {sys.version.split()[0]}" in current
    assert "GIL" in current and "service started" in current

    # Writes on every channel land in the new file.
    os.write(2, b"after-rotate-stderr\n")
    print("after-rotate-stdout", flush=True)
    _stderr_sink(sys.stderr)("after-rotate-sink\n")
    sys.stderr.flush()
    assert "after-rotate-stderr" in log.read_text()
    assert "after-rotate-stdout" in log.read_text()
    assert "after-rotate-sink" in log.read_text()
    os.close(source)


def test_sink_writes_to_the_stream_bound_when_added(restore_fds, monkeypatch) -> None:
    """A later swap of sys.stderr (pytest's capsys, a CLI capturing its output) gets no log lines."""
    bound, swapped = io.StringIO(), io.StringIO()
    sink = _stderr_sink(bound)
    monkeypatch.setattr(sys, "stderr", swapped)

    sink("a log line\n")

    assert bound.getvalue() == "a log line\n"
    assert swapped.getvalue() == ""


def test_faulthandler_dump_lands_in_new_file(restore_fds, tmp_path: Path) -> None:
    log = tmp_path / "service.log"
    log.write_text("old\n" * 10)
    source = _point_fds_at(log)

    state = service_log_rotation.startup(log, cap=CAP)
    assert state is not None
    os.write(2, b"y" * CAP + b"\n")
    _force_check(state)

    faulthandler.dump_traceback(file=2, all_threads=False)
    content = log.read_text()
    assert "Stack (most recent call first):" in content
    assert "old\n" not in content
    os.close(source)


def test_oversized_old_log_is_trimmed_at_startup(restore_fds, tmp_path: Path) -> None:
    lines = "".join(f"line {i}\n" for i in range(2000))
    log = tmp_path / "service.log"
    log.write_text(lines)
    assert log.stat().st_size > CAP
    _point_fds_at(log)

    state = service_log_rotation.startup(log, cap=CAP)
    assert state is not None
    assert state.disabled is False

    previous = tmp_path / "service.log.1"
    assert previous.stat().st_size <= CAP
    kept = previous.read_bytes()
    assert kept.endswith(b"line 1999\n")  # the old last line survives
    # It starts at a line boundary: the first kept line is whole, so the file is complete lines.
    start = len(lines.encode()) - CAP
    expected = lines.encode()[lines.encode().index(b"\n", start) + 1 :]
    assert kept == expected
    # The new file starts with this launch's header.
    assert "previous lines are in service.log.1" in log.read_text()


def test_rotation_while_running_renames_and_never_copies(restore_fds, tmp_path: Path) -> None:
    """Past the cap at a running check, the file is renamed as it is: no copy inside the sink."""
    log = tmp_path / "service.log"
    log.write_text("start\n")
    source = _point_fds_at(log)
    state = service_log_rotation.startup(log, cap=CAP)
    assert state is not None
    original_inode = log.stat().st_ino
    os.write(2, b"z" * (CAP + 500))  # over the cap, as a check between loguru writes finds it
    size_before = log.stat().st_size

    _force_check(state)

    previous = tmp_path / "service.log.1"
    assert previous.stat().st_ino == original_inode  # renamed, not rewritten
    assert previous.stat().st_size == size_before
    assert not (tmp_path / "service.log.1.trim").exists()
    assert "previous lines are in service.log.1" in log.read_text()
    os.close(source)


def test_follows_a_rotation_by_another_process(restore_fds, tmp_path: Path) -> None:
    log = tmp_path / "service.log"
    log.write_text("old content\n")
    source = _point_fds_at(log)

    state = service_log_rotation.startup(log, cap=CAP)
    assert state is not None

    # Another process rotates: the path becomes a new file; this process must follow, not rename.
    os.replace(log, tmp_path / "service.log.1")
    log.write_text("new content\n")

    _force_check(state)

    os.write(2, b"after-follow\n")
    assert log.read_text() == "new content\nafter-follow\n"  # same file, still not renamed
    assert (tmp_path / "service.log.1").read_text() == "old content\n"
    os.close(source)


def test_noop_when_fd2_is_a_pipe(restore_fds, tmp_path: Path) -> None:
    log = tmp_path / "service.log"
    log.write_text("z" * (2 * CAP))
    read_end, write_end = os.pipe()
    os.dup2(write_end, 2)

    assert service_log_rotation.startup(log, cap=CAP) is None
    service_log_rotation.check()  # no state: nothing happens, nothing raises

    assert not (tmp_path / "service.log.1").exists()
    assert log.read_text() == "z" * (2 * CAP)
    os.close(read_end)
    os.close(write_end)


def test_noop_when_fd2_is_a_different_file(restore_fds, tmp_path: Path) -> None:
    log = tmp_path / "service.log"
    log.write_text("z" * (2 * CAP))
    other = tmp_path / "other.log"
    other.write_text("unrelated\n")
    source = _point_fds_at(other)

    assert service_log_rotation.startup(log, cap=CAP) is None
    service_log_rotation.check()

    assert not (tmp_path / "service.log.1").exists()
    assert log.read_text() == "z" * (2 * CAP)
    os.close(source)


def test_only_the_startup_process_rotates(restore_fds, tmp_path: Path) -> None:
    log = tmp_path / "service.log"
    log.write_text("old\n" * 10)
    source = _point_fds_at(log)

    state = service_log_rotation.startup(log, cap=CAP)
    assert state is not None
    state.owner_pid = 999_999  # not this process: a child may never rename the file
    os.write(2, b"y" * CAP + b"\n")
    _force_check(state)

    assert not (tmp_path / "service.log.1").exists()
    os.close(source)


def test_startup_without_a_log_file_is_a_noop(restore_fds, tmp_path: Path) -> None:
    assert service_log_rotation.startup(tmp_path / "missing.log", cap=CAP) is None