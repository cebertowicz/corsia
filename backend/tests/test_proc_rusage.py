"""The process page-in and device-read counters behind the ``proc_`` log fields."""

from __future__ import annotations

import ctypes
import fcntl
import io
import mmap
import os
import subprocess
import sys
from types import SimpleNamespace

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


class _RusageV4(ctypes.Structure):
    """struct rusage_info_v4, field by field from <sys/resource.h>: the offsets are the compiler's, not the module's."""

    _fields_ = [("ri_uuid", ctypes.c_uint8 * 16)] + [(name, ctypes.c_uint64) for name in (
        "ri_user_time", "ri_system_time", "ri_pkg_idle_wkups", "ri_interrupt_wkups", "ri_pageins", "ri_wired_size",
        "ri_resident_size", "ri_phys_footprint", "ri_proc_start_abstime", "ri_proc_exit_abstime",
        "ri_child_user_time", "ri_child_system_time", "ri_child_pkg_idle_wkups", "ri_child_interrupt_wkups",
        "ri_child_pageins", "ri_child_elapsed_abstime", "ri_diskio_bytesread", "ri_diskio_byteswritten",
        "ri_cpu_time_qos_default", "ri_cpu_time_qos_maintenance", "ri_cpu_time_qos_background",
        "ri_cpu_time_qos_utility", "ri_cpu_time_qos_legacy", "ri_cpu_time_qos_user_initiated",
        "ri_cpu_time_qos_user_interactive", "ri_billed_system_time", "ri_serviced_system_time", "ri_logical_writes",
        "ri_lifetime_max_phys_footprint", "ri_instructions", "ri_cycles", "ri_billed_energy", "ri_serviced_energy",
        "ri_interval_max_phys_footprint", "ri_runnable_time")]


_V2_BYTES = 160


def _kernel(refused=(), timebase=(125, 3)):
    """A stand-in library: every struct field holds its own power of two, so any wrong offset changes the answer."""
    struct = _RusageV4(**{name: 1 << index for index, (name, _type) in enumerate(_RusageV4._fields_[1:])})
    asked: list[int] = []

    def proc_pid_rusage(_pid, flavour, address):
        asked.append(flavour)
        if flavour in refused:
            return -1
        ctypes.memmove(address, ctypes.byref(struct), ctypes.sizeof(struct) if flavour == 4 else _V2_BYTES)
        return 0

    def mach_timebase_info(reference):
        reference._obj.numer, reference._obj.denom = timebase
        return 0

    return SimpleNamespace(proc_pid_rusage=proc_pid_rusage, mach_timebase_info=mach_timebase_info), struct, asked


def test_every_counter_is_read_from_its_own_field_and_ticks_become_seconds():
    library, struct, asked = _kernel()
    assert ctypes.sizeof(struct) == 296

    reading = proc_rusage._bind_darwin(library)()

    tick = 125 / 3 / 1e9  # Apple silicon's timebase: a tick is not a nanosecond
    assert (reading.pageins, reading.disk_read_bytes) == (struct.ri_pageins, struct.ri_diskio_bytesread)
    assert reading.scheduling.cpu == pytest.approx((struct.ri_user_time + struct.ri_system_time) * tick, rel=1e-12)
    assert reading.scheduling.runnable == pytest.approx(struct.ri_runnable_time * tick, rel=1e-12)
    assert reading.scheduling.low_class_cpu == pytest.approx(
        (struct.ri_cpu_time_qos_utility + struct.ri_cpu_time_qos_background
         + struct.ri_cpu_time_qos_maintenance) * tick, rel=1e-12)
    assert asked == [4]  # one kernel call answers everything


def test_a_refused_flavour_4_keeps_the_older_counters_and_prints_no_scheduling_field(monkeypatch):
    library, struct, asked = _kernel(refused=(4,))
    monkeypatch.setattr(proc_rusage, "_READ", proc_rusage._bind_darwin(library))

    started = proc_rusage.counters()

    assert asked == [4, 2]
    assert started == (struct.ri_pageins, struct.ri_diskio_bytesread, None)
    assert proc_rusage.snapshot() == (struct.ri_pageins, struct.ri_diskio_bytesread)
    assert proc_rusage.format_hold(started) == " proc_pageins=0 proc_disk_read_kb=0"
    assert proc_rusage.format_minute(started, started) == ""


def test_a_kernel_that_refuses_both_flavours_prints_nothing(monkeypatch):
    library, _struct, _asked = _kernel(refused=(4, 2))
    monkeypatch.setattr(proc_rusage, "_READ", proc_rusage._bind_darwin(library))

    assert proc_rusage.counters() is None and proc_rusage.snapshot() is None
    assert proc_rusage.format_hold(proc_rusage.Counters(1, 1, None)) == ""
    assert proc_rusage.format_minute(None, None) == ""


def test_core_wait_is_the_runnable_time_less_the_time_on_a_core(monkeypatch):
    started = proc_rusage.Counters(100, 4096, proc_rusage.Scheduling(10.0, 50.0, 2.0))
    now = proc_rusage.Counters(133, 4096 + 70 * 1024, proc_rusage.Scheduling(11.5, 58.0, 2.25))
    monkeypatch.setattr(proc_rusage, "counters", lambda: now)

    assert proc_rusage.format_hold(started) == (
        " proc_pageins=33 proc_disk_read_kb=70 proc_core_wait=6.500s proc_low_class_cpu=0.250s")
    assert proc_rusage.format_minute(started, now) == (
        " proc_cpu_seconds=1.50 proc_core_wait_seconds=6.50 proc_low_class_cpu_seconds=0.25")


def test_core_wait_is_never_negative():
    # Always on a core: runnable time and CPU time are the same thing, give or take the clock.
    started = proc_rusage.Counters(0, 0, proc_rusage.Scheduling(10.0, 50.0, 2.0))
    now = proc_rusage.Counters(0, 0, proc_rusage.Scheduling(11.5, 51.4, 2.0))

    assert " proc_core_wait_seconds=0.00 " in proc_rusage.format_minute(started, now)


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


def test_each_disk_figure_is_read_from_its_own_field(monkeypatch):
    library, struct, asked = _kernel()
    monkeypatch.setattr(proc_rusage, "_CALL", proc_rusage._bind_call(library))

    assert proc_rusage.disk_bytes(1) == (struct.ri_diskio_bytesread, struct.ri_diskio_byteswritten)
    assert asked == [2]


def test_a_system_without_the_call_has_no_disk_bytes(monkeypatch):
    monkeypatch.setattr(proc_rusage, "_CALL", None)
    assert proc_rusage.disk_bytes(os.getpid()) is None


def test_disk_bytes_are_available_only_where_there_is_a_call(monkeypatch):
    monkeypatch.setattr(proc_rusage, "_CALL", None)
    assert proc_rusage.disk_bytes_available() is False
    monkeypatch.setattr(proc_rusage, "_CALL", object())
    assert proc_rusage.disk_bytes_available() is True
