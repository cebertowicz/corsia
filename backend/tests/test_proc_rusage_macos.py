"""The real macOS kernel calls behind ``infra.proc_rusage``; listed in ``macos_only_tests.txt``."""

from __future__ import annotations

import fcntl
import mmap
import os
import subprocess
import sys

import pytest

import infra.proc_rusage as proc_rusage

_PAGE_BYTES = 16_384  # the page size this Mac faults at
_F_NOCACHE = 48  # fcntl.h F_NOCACHE: keep the data out of the buffer cache


def test_the_counters_answer_twice_without_going_backwards():
    if not proc_rusage.available():
        pytest.skip("this platform keeps no per-process page-in or device-read counter")

    first = proc_rusage.snapshot()
    second = proc_rusage.snapshot()

    assert first is not None and second is not None
    assert len(first) == len(second) == 2
    assert all(value >= 0 for value in (*first, *second))
    # Both count from process start, so neither can go backwards between two reads.
    assert second[0] >= first[0] and second[1] >= first[1]


def test_a_cold_read_moves_at_least_one_counter(tmp_path):
    """The counters answer the real thing, not a field read from the wrong offset.

    A write that bypasses the buffer cache, then a first touch of every page, has to
    be answered by one of them: pages brought in, or bytes taken from the device.
    This is the test an always-zero field would fail.
    """
    if not proc_rusage.available():
        pytest.skip("this platform keeps no per-process page-in or device-read counter")

    size = 64 << 20
    path = tmp_path / "cold.bin"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        fcntl.fcntl(descriptor, _F_NOCACHE, 1)
        os.write(descriptor, os.urandom(size))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)

    before = proc_rusage.snapshot()
    descriptor = os.open(path, os.O_RDONLY)
    try:
        with mmap.mmap(descriptor, size, access=mmap.ACCESS_READ) as region:
            touched = sum(1 for offset in range(0, size, _PAGE_BYTES) if region[offset] >= 0)
    finally:
        os.close(descriptor)
    now = proc_rusage.snapshot()
    assert touched == size // _PAGE_BYTES
    assert now[0] > before[0] or now[1] > before[1]
    assert proc_rusage.disk_read_bytes() >= now[1]
    # The same window, rendered: the field pair appears whenever the platform answers.
    assert proc_rusage.format_window(before).startswith(" proc_pageins=")


def test_this_kernel_answers_the_scheduling_counters():
    if not proc_rusage.available():
        pytest.skip("this platform keeps no per-process scheduling counter")

    first, second = proc_rusage.counters(), proc_rusage.counters()

    assert first.scheduling is not None and second.scheduling is not None
    assert first.scheduling.cpu > 0 and first.scheduling.runnable > 0
    assert all(after >= before for before, after in zip(first.scheduling, second.scheduling))


# Writes past the buffer cache and syncs, so the bytes are on the device, then waits to be read.
_WRITER = """
import fcntl, os, sys
sys.stdin.readline()
descriptor = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT, 0o600)
fcntl.fcntl(descriptor, int(sys.argv[2]), 1)
os.write(descriptor, os.urandom(int(sys.argv[3])))
os.fsync(descriptor)
print("written", flush=True)
sys.stdin.readline()
"""


@pytest.mark.skipif(sys.platform != "darwin", reason="proc_pid_rusage is macOS only")
def test_this_and_a_child_process_s_disk_bytes_rise_by_what_the_child_wrote(tmp_path):
    size = 4 << 20
    own = proc_rusage.disk_bytes(os.getpid())
    assert own is not None and all(value >= 0 for value in own)
    command = [sys.executable, "-c", _WRITER, str(tmp_path / "written.bin"), str(_F_NOCACHE), str(size)]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        before = proc_rusage.disk_bytes(child.pid)
        child.stdin.write("go\n")
        child.stdin.flush()
        assert child.stdout.readline() == "written\n"
        after = proc_rusage.disk_bytes(child.pid)
        child.stdin.write("done\n")
    assert before is not None and after is not None
    assert after[1] - before[1] >= size
    assert after[0] >= before[0]


def test_a_process_that_does_not_exist_has_no_disk_bytes():
    assert proc_rusage.disk_bytes(2**31 - 1) is None


@pytest.mark.skipif(sys.platform != "darwin", reason="proc_pid_rusage is macOS only")
@pytest.mark.skipif(
    bool(os.environ.get("CORSIA_THREAD_ID")), reason="an agent shell's sandbox may refuse to read a non-child process")
def test_the_disk_bytes_of_a_same_user_process_that_is_not_a_child_can_be_read():
    # The parent (in CI, the job's shell) outlives the test and is not this process's child.
    reading = proc_rusage.disk_bytes(os.getppid())

    assert reading is not None
    assert len(reading) == 2 and all(isinstance(value, int) and value >= 0 for value in reading)
