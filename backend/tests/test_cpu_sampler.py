"""Behavioral coverage for the in-process native-thread CPU sampler."""

from __future__ import annotations

import ctypes
import logging
import queue
import sys
import threading
import time
import weakref

import app_startup_runtime
import pytest
from infra import cpu_sampler, thread_cpu
from tools import log_read


def _busy_worker(started: threading.Event, release: threading.Event) -> None:
    started.set()
    value = 0
    while not release.is_set():
        value += 1


def _event_wait_worker(started: threading.Event, release: threading.Event) -> None:
    started.set()
    release.wait()


def _queue_wait_worker(started: threading.Event, work: queue.Queue[None]) -> None:
    started.set()
    work.get()


def _thread_cpu_seconds(sampler: cpu_sampler.CpuSampler, name: str) -> float:
    return next(
        seconds
        for label, seconds in sampler._thread_cpu_seconds.items()
        if label.startswith(name)
    )


def test_busy_thread_is_ranked_first_while_event_and_queue_waiters_use_no_cpu() -> None:
    release = threading.Event()
    queue_work: queue.Queue[None] = queue.Queue()
    busy_started, event_started, queue_started = threading.Event(), threading.Event(), threading.Event()
    busy = threading.Thread(
        target=_busy_worker, args=(busy_started, release), name="controlled-busy", daemon=True,
    )
    event_waiter = threading.Thread(
        target=_event_wait_worker, args=(event_started, release), name="event-waiter", daemon=True,
    )
    queue_waiter = threading.Thread(
        target=_queue_wait_worker, args=(queue_started, queue_work), name="queue-waiter", daemon=True,
    )
    for worker in (busy, event_waiter, queue_waiter):
        worker.start()
    assert busy_started.wait(1)
    assert event_started.wait(1)
    assert queue_started.wait(1)

    sampler = cpu_sampler.CpuSampler()
    try:
        assert sampler.sample_once() == 0
        # Let the operating system account CPU for the real busy thread while
        # both waiters remain blocked; no fabricated per-thread counters.
        time.sleep(0.2)
        assert sampler.sample_once() > 0
    finally:
        release.set()
        queue_work.put(None)
        for worker in (busy, event_waiter, queue_waiter):
            worker.join(1)

    busy_cpu = _thread_cpu_seconds(sampler, "controlled-busy")
    total_cpu = sum(sampler._thread_cpu_seconds.values())
    assert max(sampler._thread_cpu_seconds, key=sampler._thread_cpu_seconds.get).startswith("controlled-busy")
    assert busy_cpu / total_cpu > 0.5
    assert all("event-waiter" not in label for label in sampler._thread_cpu_seconds)
    assert all("queue-waiter" not in label for label in sampler._thread_cpu_seconds)
    assert any("_busy_worker" in signature for signature in sampler._stack_cpu_seconds)


def test_start_is_idempotent_and_stop_joins_within_the_requested_bound() -> None:
    sampler = cpu_sampler.CpuSampler()
    sampler.start()
    first_thread = sampler._thread
    sampler.start()
    assert sampler._thread is first_thread
    started = time.monotonic()
    sampler.stop(timeout=0.2)
    assert time.monotonic() - started < 0.2
    assert not sampler.is_running()
    sampler.stop(timeout=0.2)


def test_summary_reports_cpu_deltas_threads_stacks_sampler_and_tick_lag(caplog) -> None:
    # Production leaves the stdlib root logger at WARNING; the summary must pass it.
    caplog.set_level(logging.WARNING, logger="infra.cpu_sampler")
    sampler = cpu_sampler.CpuSampler()
    sampler._process_cpu_seconds = 1.25
    sampler._sampler_cpu_seconds = 0.05
    sampler._max_tick_lag_seconds = 0.012
    sampler._thread_cpu_seconds["worker"] = 1.2
    sampler._stack_cpu_seconds["thread_group=worker sample=active stack=backend/x.py:work:1"] = 1.2

    sampler.emit_summary(window_seconds=60)

    summary, stack = (record.getMessage() for record in caplog.records[-2:])
    assert summary == (
        "cpu sampler: process_cpu_seconds=1.250000 window_seconds=60.000 "
        "sampler_cpu_seconds=0.050000 max_tick_lag_seconds=0.012000 "
        "top_stacks=1 other=0.050000s "
        "top_threads=[1.200000s worker]"
    )
    assert stack == (
        "cpu sampler stack: rank=1 seconds=1.200000 "
        "thread_group=worker sample=active stack=backend/x.py:work:1"
    )
    assert len(summary) <= cpu_sampler.MAX_SUMMARY_CHARS
    assert not sampler._thread_cpu_seconds
    assert not sampler._stack_cpu_seconds


def test_unmapped_native_thread_is_attributed_without_a_python_frame() -> None:
    snapshots = iter(
        (
            {777: 5.0},
            {777: 5.4},
        )
    )
    sampler = cpu_sampler.CpuSampler(
        thread_cpu_reader=lambda: next(snapshots),
        threads=lambda: [],
        current_frames=lambda: {},
    )

    assert sampler.sample_once() == 0
    assert sampler.sample_once() == 1
    assert sampler._thread_cpu_seconds["unmapped-native-N"] == pytest.approx(0.4)
    assert sampler._stack_cpu_seconds[
        "thread_group=unmapped-native-N sample=unmapped stack=python-unmapped"
    ] == pytest.approx(0.4)


class _FakeFrame:
    """Stand-in for one sampled frame.

    Instance attributes, not the per-call class the other tests build: a weakref to a
    frame made here tracks exactly who still holds it, which is what the capture tests
    assert. ``back`` is the caller the ``f_back`` walk reaches.
    """

    def __init__(self, name: str, back: "_FakeFrame | None" = None) -> None:
        self.f_code = type("Code", (), {"co_filename": f"{cpu_sampler._BACKEND_PREFIX}work.py", "co_name": name})()
        self.f_lineno = 7
        self.f_back = back


def test_sample_once_captures_each_stack_once_and_keeps_no_frame_reference(monkeypatch) -> None:
    current = threading.current_thread()
    capture_ticks: list[int] = []
    frames_alive_at_accounting: list[bool] = []
    refs_from_last_capture: list = []

    def current_frames():
        capture_ticks.append(len(capture_ticks))
        frame = _FakeFrame("inner", _FakeFrame("outer"))
        refs_from_last_capture.clear()
        refs_from_last_capture.extend([weakref.ref(frame), weakref.ref(frame.f_back)])
        return {current.ident: frame}

    snapshots = iter(
        (
            {current.native_id: 1.0},
            {current.native_id: 1.4},
            {current.native_id: 2.1},
        )
    )
    sampler = cpu_sampler.CpuSampler(
        thread_cpu_reader=lambda: next(snapshots),
        threads=lambda: [current],
        current_frames=current_frames,
    )
    account_cpu_seconds = sampler._add_cpu_seconds

    def account_after_check(thread_label: str, signature: str, delta: float) -> None:
        # Every frame the capture read, including the caller its f_back walk reached, must be
        # unreferenced by the time this thread's CPU is attributed.
        frames_alive_at_accounting.append(any(ref() is not None for ref in refs_from_last_capture))
        account_cpu_seconds(thread_label, signature, delta)

    monkeypatch.setattr(sampler, "_add_cpu_seconds", account_after_check)

    # The first snapshot only baselines CPU, so it must not look at any thread's frame.
    assert sampler.sample_once() == 0
    assert capture_ticks == []
    assert sampler.sample_once() == 1
    assert sampler.sample_once() == 1

    assert capture_ticks == [0, 1]
    assert frames_alive_at_accounting == [False, False]
    assert list(sampler._stack_cpu_seconds) == [
        "thread_group=MainThread sample=active stack=work.py:inner:7 <- work.py:outer:7"
    ]
    assert sampler._thread_cpu_seconds["MainThread"] == pytest.approx(1.1)


def test_sample_once_reports_a_mapped_thread_without_a_frame_as_unavailable() -> None:
    current = threading.current_thread()
    snapshots = iter(({current.native_id: 1.0}, {current.native_id: 1.25}))
    sampler = cpu_sampler.CpuSampler(
        thread_cpu_reader=lambda: next(snapshots),
        threads=lambda: [current],
        current_frames=lambda: {},
    )

    assert sampler.sample_once() == 0
    assert sampler.sample_once() == 1

    assert sampler._thread_cpu_seconds["MainThread"] == pytest.approx(0.25)
    assert sampler._stack_cpu_seconds[
        "thread_group=unmapped-native-N sample=unmapped stack=python-frame-unavailable"
    ] == pytest.approx(0.25)


def test_sample_once_attributes_mapped_and_unmapped_threads_in_one_tick() -> None:
    current = threading.current_thread()
    snapshots = iter(
        (
            {current.native_id: 1.0, 999: 5.0},
            {current.native_id: 1.3, 999: 5.6},
        )
    )
    sampler = cpu_sampler.CpuSampler(
        thread_cpu_reader=lambda: next(snapshots),
        threads=lambda: [current],
        current_frames=lambda: {current.ident: _FakeFrame("inner")},
    )

    assert sampler.sample_once() == 0
    assert sampler.sample_once() == 2

    assert sampler._thread_cpu_seconds["MainThread"] == pytest.approx(0.3)
    assert sampler._thread_cpu_seconds["unmapped-native-N"] == pytest.approx(0.6)
    assert sampler._process_cpu_seconds == pytest.approx(0.9)
    assert set(sampler._stack_cpu_seconds) == {
        "thread_group=MainThread sample=active stack=work.py:inner:7",
        "thread_group=unmapped-native-N sample=unmapped stack=python-unmapped",
    }


def test_thread_groups_and_idle_samples_are_stable_and_visible() -> None:
    assert cpu_sampler._thread_group("db_12") == "db_N"
    assert cpu_sampler._thread_group("ThreadPoolExecutor-12_3") == "ThreadPoolExecutor-N_N"

    frame = type(
        "Frame",
        (),
        {
            "f_code": type(
                "Code",
                (),
                {
                    "co_filename": f"{cpu_sampler._STDLIB_PREFIX}concurrent/futures/thread.py",
                    "co_name": "_worker",
                },
            )(),
            "f_lineno": 42,
            "f_back": None,
        },
    )()
    assert cpu_sampler._signature(frame, "ThreadPoolExecutor-N_N") == (
        "thread_group=ThreadPoolExecutor-N_N sample=idle "
        "stack=stdlib/thread.py:_worker:42"
    )


def test_stack_signature_keeps_six_innermost_frames() -> None:
    frame = None
    for line in reversed(range(7)):
        frame = type(
            "Frame",
            (),
            {
                "f_code": type(
                    "Code", (), {"co_filename": "/tmp/stack.py", "co_name": f"frame_{line}"}
                )(),
                "f_lineno": line,
                "f_back": frame,
            },
        )()

    assert cpu_sampler._signature(frame, "worker") == (
        "thread_group=worker sample=active stack=external/stack.py:frame_0:0 <- "
        "external/stack.py:frame_1:1 <- external/stack.py:frame_2:2 <- "
        "external/stack.py:frame_3:3 <- external/stack.py:frame_4:4 <- "
        "external/stack.py:frame_5:5"
    )


def _chain(*frames: tuple[str, str]):
    """Build a fake innermost frame from (backend-relative path, function) pairs, innermost first."""
    frame = None
    for line, (path, name) in reversed(list(enumerate(frames))):
        frame = type(
            "Frame",
            (),
            {
                "f_code": type(
                    "Code", (), {"co_filename": f"{cpu_sampler._BACKEND_PREFIX}{path}", "co_name": name}
                )(),
                "f_lineno": line,
                "f_back": frame,
            },
        )()
    return frame


def test_stack_signature_skips_memo_plumbing_to_reach_the_caller() -> None:
    frame = _chain(
        ("connections/vendor_accounts.py", "list_accounts"),
        ("connections/fact_memo.py", "<lambda>"),
        ("connections/fact_memo.py", "memoized"),
        ("connections/fact_memo.py", "wrapper"),
        ("llm/harness_catalog.py", "<listcomp>"),
        ("llm/harness_catalog.py", "account_rows"),
        ("llm/resolution.py", "_target_row"),
        ("infra/input_writes.py", "write_input"),
    )

    assert cpu_sampler._signature(frame, "db_N") == (
        "thread_group=db_N sample=active stack=connections/vendor_accounts.py:list_accounts:0 <- "
        "llm/harness_catalog.py:<listcomp>:4 <- llm/harness_catalog.py:account_rows:5 <- "
        "llm/resolution.py:_target_row:6 <- infra/input_writes.py:write_input:7"
    )


def test_stack_signature_names_the_caller_of_a_real_memoized_reader() -> None:
    from connections import fact_memo

    captured: list[str] = []

    @fact_memo.memoized_reader
    def read_rows(db, kind: str) -> int:
        captured.append(cpu_sampler._signature(sys._getframe(), "db_N"))
        return 0

    def caller_of_the_reader() -> None:
        with fact_memo.fact_reads():
            read_rows(object(), "rows")

    caller_of_the_reader()

    stack = captured[0].split("stack=", 1)[1].split(" <- ")
    assert [entry.split(":")[1] for entry in stack[:2]] == ["read_rows", "caller_of_the_reader"]
    assert not any(entry.startswith("connections/fact_memo.py:") for entry in stack)


def test_stack_signature_keeps_memo_work_when_it_is_innermost() -> None:
    frame = _chain(
        ("connections/fact_memo.py", "arguments_of"),
        ("connections/fact_memo.py", "wrapper"),
        ("llm/harness_catalog.py", "account_rows"),
    )

    assert cpu_sampler._signature(frame, "db_N") == (
        "thread_group=db_N sample=active stack=connections/fact_memo.py:arguments_of:0 <- "
        "llm/harness_catalog.py:account_rows:2"
    )


def test_summary_building_stays_cheap_with_sixty_thread_groups(caplog) -> None:
    caplog.set_level(logging.WARNING, logger="infra.cpu_sampler")
    sampler = cpu_sampler.CpuSampler()
    sampler._process_cpu_seconds = 6.0
    sampler._thread_cpu_seconds = {f"worker-{index}": 0.1 for index in range(60)}
    sampler._stack_cpu_seconds = {
        (
            f"thread_group=worker-{index} sample=active "
            f"stack=backend/x.py:work:{index} <- backend/y.py:caller:{index}"
        ): 0.1
        for index in range(60)
    }

    started = time.process_time()
    sampler.emit_summary(window_seconds=60)

    assert time.process_time() - started < 0.1
    messages = [record.getMessage() for record in caplog.records]
    stacks = [message for message in messages if message.startswith("cpu sampler stack:")]
    assert len(stacks) == cpu_sampler.SUMMARY_ENTRY_COUNT
    assert [message.split()[3] for message in stacks] == [
        f"rank={rank}" for rank in range(1, cpu_sampler.SUMMARY_ENTRY_COUNT + 1)
    ]
    assert all(len(message) <= log_read.MESSAGE_MAX_CHARS for message in messages)


def test_every_record_fits_log_read_cap_with_oversized_labels_and_stacks(caplog) -> None:
    caplog.set_level(logging.WARNING, logger="infra.cpu_sampler")
    sampler = cpu_sampler.CpuSampler()
    sampler._process_cpu_seconds = 6.0
    sampler._thread_cpu_seconds = {f"{index:02d}-" + "t" * 500: 0.1 for index in range(60)}
    sampler._stack_cpu_seconds = {
        f"thread_group=db_N sample=active stack={index:02d} " + "s" * 5_000: 0.1
        for index in range(60)
    }

    sampler.emit_summary(window_seconds=60)

    messages = [record.getMessage() for record in caplog.records]
    summary = messages[0]
    stacks = [message for message in messages if message.startswith("cpu sampler stack:")]
    assert len(stacks) == cpu_sampler.SUMMARY_ENTRY_COUNT
    # The reader cuts any record longer than its cap; none may reach it.
    assert all(len(message) <= log_read.MESSAGE_MAX_CHARS for message in messages)
    assert all(stack.endswith("...") for stack in stacks)
    # The window totals survive; only the lowest-ranked threads are dropped.
    assert "top_stacks=15 other=4.500000s top_threads=[" in summary


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc format")
def test_linux_stat_parser_handles_parentheses_and_spaces_in_comm() -> None:
    fields = ["S", *["0"] * 10, "17", "19"]
    stat = f"123 (worker name) with parens) {' '.join(fields)}"

    assert thread_cpu._linux_stat_cpu_ticks(stat) == (17, 19)


def test_darwin_reader_deallocates_every_port_and_array_when_thread_info_fails() -> None:
    class FakeLibc:
        def __init__(self) -> None:
            self.ports = (thread_cpu._MACH_PORT_T * 2)(101, 102)
            self.deallocated_ports: list[int] = []
            self.deallocated_arrays: list[tuple[int, int]] = []

        def task_threads(self, _task, threads_out, count_out) -> int:
            ctypes.cast(
                threads_out,
                ctypes.POINTER(ctypes.POINTER(thread_cpu._MACH_PORT_T)),
            )[0] = ctypes.cast(self.ports, ctypes.POINTER(thread_cpu._MACH_PORT_T))
            ctypes.cast(count_out, ctypes.POINTER(thread_cpu._MACH_MSG_TYPE_NUMBER_T))[0] = 2
            return 0

        def thread_info(self, port, flavor, _out, _count) -> int:
            # The first port cannot identify itself; the second cannot read CPU time.
            return 1 if port == 101 and flavor == thread_cpu._THREAD_IDENTIFIER_INFO else 1

        def mach_port_deallocate(self, _task, port) -> int:
            self.deallocated_ports.append(port)
            return 0

        def vm_deallocate(self, _task, address, size) -> int:
            self.deallocated_arrays.append((int(address.value), int(size)))
            return 0

    libc = FakeLibc()

    assert thread_cpu._darwin_thread_cpu_seconds(libc, 77) == {}
    assert libc.deallocated_ports == [101, 102]
    assert libc.deallocated_arrays == [
        (ctypes.addressof(libc.ports), 2 * ctypes.sizeof(thread_cpu._MACH_PORT_T))
    ]


def test_unavailable_reader_prevents_start_and_logs_once(monkeypatch, caplog) -> None:
    cpu_sampler.stop_cpu_sampler()
    caplog.set_level(logging.WARNING, logger="infra.cpu_sampler")
    monkeypatch.setenv(cpu_sampler.ENABLE_ENV, "1")
    monkeypatch.setattr(cpu_sampler, "_unavailable_logged", False)
    monkeypatch.setattr(
        cpu_sampler,
        "thread_cpu_seconds",
        lambda: (_ for _ in ()).throw(thread_cpu.ThreadCpuUnavailable("not available")),
    )

    assert not cpu_sampler.start_cpu_sampler()
    assert not cpu_sampler.start_cpu_sampler()
    assert caplog.text.count("per-thread CPU unavailable; not starting") == 1
    assert cpu_sampler._sampler is None


def test_environment_disable_never_starts_global_sampler(monkeypatch) -> None:
    cpu_sampler.stop_cpu_sampler()
    monkeypatch.setenv(cpu_sampler.ENABLE_ENV, "0")

    assert not cpu_sampler.start_cpu_sampler()
    assert cpu_sampler._sampler is None


def test_apply_cpu_profiler_starts_and_stops_with_the_flag(monkeypatch) -> None:
    cpu_sampler.stop_cpu_sampler()
    monkeypatch.delenv(cpu_sampler.ENABLE_ENV, raising=False)
    try:
        assert cpu_sampler.apply_cpu_profiler(True)
        assert cpu_sampler._sampler is not None and cpu_sampler._sampler.is_running()
        assert cpu_sampler.apply_cpu_profiler(True)

        assert not cpu_sampler.apply_cpu_profiler(False)
        assert cpu_sampler._sampler is None
        assert not cpu_sampler.apply_cpu_profiler(False)
    finally:
        cpu_sampler.stop_cpu_sampler()


def test_apply_cpu_profiler_keeps_the_env_override_on_when_the_flag_is_off(monkeypatch) -> None:
    cpu_sampler.stop_cpu_sampler()
    try:
        assert cpu_sampler.apply_cpu_profiler(False, {cpu_sampler.ENABLE_ENV: "1"})
        assert cpu_sampler._sampler is not None and cpu_sampler._sampler.is_running()
    finally:
        cpu_sampler.stop_cpu_sampler()


def test_boot_applies_the_saved_flag(monkeypatch) -> None:
    applied: list[bool] = []
    monkeypatch.setattr(app_startup_runtime, "apply_cpu_profiler", applied.append)
    import infra.settings as settings

    monkeypatch.setattr(settings, "get_feature_flags", lambda: {"cpu_profiler": True})
    app_startup_runtime._apply_saved_cpu_profiler()
    monkeypatch.setattr(settings, "get_feature_flags", lambda: {})
    app_startup_runtime._apply_saved_cpu_profiler()

    assert applied == [True, False]


def test_boot_starts_the_sampler_from_the_env_override_with_the_flag_off(monkeypatch) -> None:
    cpu_sampler.stop_cpu_sampler()
    import infra.settings as settings

    monkeypatch.setattr(settings, "get_feature_flags", lambda: {})
    monkeypatch.setenv(cpu_sampler.ENABLE_ENV, "1")
    try:
        app_startup_runtime._apply_saved_cpu_profiler()
        assert cpu_sampler.cpu_sampler_running()
    finally:
        cpu_sampler.stop_cpu_sampler()


def test_sampler_is_off_unless_explicitly_enabled() -> None:
    assert not cpu_sampler.sampler_enabled({})
    assert not cpu_sampler.sampler_enabled({cpu_sampler.ENABLE_ENV: "0"})
    assert not cpu_sampler.sampler_enabled({cpu_sampler.ENABLE_ENV: "true"})
    assert cpu_sampler.sampler_enabled({cpu_sampler.ENABLE_ENV: "1"})


def test_default_environment_never_starts_global_sampler(monkeypatch) -> None:
    cpu_sampler.stop_cpu_sampler()
    monkeypatch.delenv(cpu_sampler.ENABLE_ENV, raising=False)

    assert not cpu_sampler.start_cpu_sampler()
    assert cpu_sampler._sampler is None


def test_runtime_log_shutdown_stops_sampler_before_log_capture(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(app_startup_runtime, "stop_cpu_sampler", lambda: calls.append("sampler"))
    monkeypatch.setattr(app_startup_runtime, "stop_corsia_logs", lambda _: calls.append("logs"))

    app_startup_runtime.stop_runtime_logs(logging.getLogger("test"))

    assert calls == ["sampler", "logs"]
