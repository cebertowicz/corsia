"""The process page-in and device-read counters behind the ``proc_`` log fields."""

from __future__ import annotations

import fcntl
import io
import mmap
import os

import pytest

import infra.proc_rusage as proc_rusage

_PAGE_BYTES = 16_384  # the page size this Mac faults at
_F_NOCACHE = 48  # fcntl.h F_NOCACHE: keep the data out of the buffer cache


def test_a_window_without_a_start_reads_as_no_fields_at_all():
    # A caller with no snapshot prints no field rather than a figure that never moves.
    assert proc_rusage.format_window(None) == ""


def test_a_window_renders_both_figures_as_counts(monkeypatch):
    monkeypatch.setattr(proc_rusage, "snapshot", lambda: (100 + 33, 4096 + 70 * 1024))

    assert proc_rusage.format_window((100, 4096)) == " proc_pageins=33 proc_disk_read_kb=70"


def test_a_window_never_reports_negative_work(monkeypatch):
    # A counter that went backwards (no source any more) is not a negative wait:
    # the field reads as nothing happened.
    monkeypatch.setattr(proc_rusage, "snapshot", lambda: (1, 1))

    assert proc_rusage.format_window((100, 4096)) == " proc_pageins=0 proc_disk_read_kb=0"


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


def test_linux_answers_the_disk_reads_from_proc(monkeypatch):
    text = "rchar: 9\nwchar: 8\nread_bytes: 12288\nwrite_bytes: 4096\n"
    monkeypatch.setattr(proc_rusage, "_READ", None)
    monkeypatch.setattr(proc_rusage, "open", lambda path, **_kw: io.StringIO(text), raising=False)
    assert proc_rusage.disk_read_bytes() == 12288


def test_a_system_without_the_counter_answers_none(monkeypatch):
    def refuse(path, **_kw):
        raise PermissionError(path)

    monkeypatch.setattr(proc_rusage, "_READ", None)
    monkeypatch.setattr(proc_rusage, "open", refuse, raising=False)
    assert proc_rusage.disk_read_bytes() is None
