"""The stall recorder writes each stall's stacks and the programs holding the most memory, logs it, and honors its cap."""

import asyncio
import io
import os
import re
import select
import signal
import sys
import threading
import time
from types import SimpleNamespace

import psutil
import pytest

from infra import loop_stall_stacks as stall

MB = 1024 * 1024


def _block_the_loop_marker(seconds: float) -> None:
    time.sleep(seconds)


def _capture_warnings():
    lines: list[str] = []
    handler = stall.logger.add(lambda message: lines.append(str(message)), level="WARNING")
    return lines, handler


async def _run_with_blocks(monkeypatch, path, blocks: list[float], max_dumps: int) -> list[str]:
    monkeypatch.setattr(stall, "STALL_SECONDS", 0.3)
    monkeypatch.setattr(stall, "TICK_SECONDS", 0.05)
    monkeypatch.setattr(stall, "MAX_DUMPS", max_dumps)
    with path.open("w") as stderr:
        monkeypatch.setattr(sys, "stderr", stderr)
        lines, handler = _capture_warnings()
        task = asyncio.create_task(stall.loop_stall_stacks_loop())
        try:
            for seconds in blocks:
                await asyncio.sleep(0.15)
                _block_the_loop_marker(seconds)
            await asyncio.sleep(0.15)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            stall.logger.remove(handler)
    return lines


def _print_answer_times(monkeypatch) -> None:
    """Print how long each signalled answer took to reach the pipe, a figure OWN_STACK_WAIT_SECONDS quotes."""
    sent: list[float] = []
    real_kill, real_poll = signal.pthread_kill, select.poll

    def kill(*args):
        sent.append(time.monotonic())
        real_kill(*args)

    def timed_poll():
        pipe = real_poll()

        def poll(milliseconds):
            ready = pipe.poll(milliseconds)
            if sent and ready:
                print(f"own stack readable {time.monotonic() - sent.pop():.6f} s after the signal")
            return ready

        return SimpleNamespace(register=pipe.register, poll=poll)

    monkeypatch.setattr(stall.signal, "pthread_kill", kill)
    monkeypatch.setattr(stall, "select", SimpleNamespace(poll=timed_poll, POLLIN=select.POLLIN))


class _FakeProc:
    """A process the memory reading can read: only the three things it asks for."""

    def __init__(self, pid: int, name: str, rss: int) -> None:
        self.pid = pid
        self._name = name
        self._rss = rss

    def name(self) -> str:
        return self._name

    def memory_info(self):
        return SimpleNamespace(rss=self._rss)


class _RefusingProc:
    """A process that ends or refuses while being read."""

    def __init__(self, pid: int, error: Exception) -> None:
        self.pid = pid
        self._error = error

    def name(self):
        raise self._error

    def memory_info(self):
        raise self._error


class _FakePsutil:
    """psutil replaced by a fixed process list; ``fail`` raises from the whole reading instead."""

    Error = psutil.Error

    def __init__(self, processes=(), fail: Exception | None = None) -> None:
        self._processes = list(processes)
        self._fail = fail
        self.iter_idents: list[int] = []

    def process_iter(self):
        self.iter_idents.append(threading.get_ident())
        if self._fail is not None:
            raise self._fail
        return iter(self._processes)


@pytest.mark.asyncio
async def test_a_stall_writes_the_most_memory_holding_programs_after_the_stacks(tmp_path, monkeypatch):
    fake = _FakePsutil(
        [
            _FakeProc(3, "/Applications/Safari.app/Contents/MacOS/Safari", 300 * MB),
            _FakeProc(1, "kernel_task", 900 * MB),
            _FakeProc(2, "node", 500 * MB),
        ]
    )
    monkeypatch.setattr(stall, "psutil", fake)
    path = tmp_path / "stderr.txt"
    await _run_with_blocks(monkeypatch, path, [0.9], max_dumps=50)
    text = path.read_text()
    assert text.count("memory by program at this stall (3 read, 0 not readable):") == 1
    # Largest first, base name only, memory in MB.
    ordered = [text.index(name) for name in ("kernel_task", "node", "Safari")]
    assert ordered == sorted(ordered)
    assert text.index("900.0 MB") < text.index("500.0 MB") < text.index("300.0 MB")
    assert "pid 1  'kernel_task'" in text
    assert "/Applications" not in text
    # After the stacks, so it cannot delay them.
    assert text.index("memory by program at this stall") > text.index("_block_the_loop_marker")
    # Read on the watcher's thread, never on the loop's.
    assert fake.iter_idents and threading.get_ident() not in fake.iter_idents


@pytest.mark.asyncio
async def test_a_process_that_refuses_counts_as_not_readable_and_the_rest_still_print(tmp_path, monkeypatch):
    fake = _FakePsutil(
        [
            _RefusingProc(4, psutil.AccessDenied(pid=4)),
            _RefusingProc(5, psutil.NoSuchProcess(pid=5)),
            _FakeProc(6, "node", 120 * MB),
        ]
    )
    monkeypatch.setattr(stall, "psutil", fake)
    path = tmp_path / "stderr.txt"
    await _run_with_blocks(monkeypatch, path, [0.9], max_dumps=50)
    text = path.read_text()
    assert text.count("memory by program at this stall (1 read, 2 not readable):") == 1
    assert "pid 6  'node'" in text


@pytest.mark.asyncio
async def test_a_memory_reading_that_fails_loses_only_that_block(tmp_path, monkeypatch):
    fake = _FakePsutil(fail=RuntimeError("boom"))
    monkeypatch.setattr(stall, "psutil", fake)
    path = tmp_path / "stderr.txt"
    lines = await _run_with_blocks(monkeypatch, path, [0.6, 0.6], max_dumps=50)
    text = path.read_text()
    assert text.count("memory by program at this stall could not be read (RuntimeError)") == 2
    # The recorder kept running: the second stall still has its own dump.
    assert text.count("event loop stuck") == 2
    stalls = [line for line in lines if "event loop stalled" in line]
    assert "dump 2 of 50 above" in stalls[1]


@pytest.mark.asyncio
async def test_a_name_that_cannot_be_encoded_is_escaped_and_the_recorder_keeps_running(tmp_path, monkeypatch):
    # The system cuts a long name at a byte limit, which can fall inside a character.
    fake = _FakePsutil([_FakeProc(7, "\u7a0b\u5e8f\udce6", 800 * MB), _FakeProc(8, "two\nlines", 700 * MB)])
    monkeypatch.setattr(stall, "psutil", fake)
    path = tmp_path / "stderr.txt"
    lines = await _run_with_blocks(monkeypatch, path, [0.6, 0.6], max_dumps=50)
    text = path.read_text(encoding="utf-8")
    assert text.count("pid 7  '\u7a0b\u5e8f\\udce6'\n") == 2
    assert text.count("pid 8  'two\\nlines'\n") == 2
    stalls = [line for line in lines if "event loop stalled" in line]
    assert "dump 2 of 50 above" in stalls[1]


@pytest.mark.asyncio
async def test_nothing_past_the_system_s_short_name_is_written(tmp_path, monkeypatch):
    # psutil returns the first word of the command line for a long name, and a program can put anything there.
    fake = _FakePsutil([_FakeProc(9, "long-program-name --token=hunter2 job 41", 800 * MB)])
    monkeypatch.setattr(stall, "psutil", fake)
    path = tmp_path / "stderr.txt"
    await _run_with_blocks(monkeypatch, path, [0.9], max_dumps=50)
    text = path.read_text()
    assert "pid 9  'long-program-na'\n" in text
    assert "hunter2" not in text


# The held reading ends its thread with SystemExit, which pytest would report as a warning.
@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.asyncio
async def test_a_stall_missed_during_a_slow_memory_reading_says_so(tmp_path, monkeypatch):
    release = threading.Event()

    class _SlowPsutil(_FakePsutil):
        def process_iter(self):
            release.wait(30)
            # The log file is closed by now: end the watcher's thread instead of writing to its old descriptor.
            raise SystemExit

    monkeypatch.setattr(stall, "psutil", _SlowPsutil())
    path = tmp_path / "stderr.txt"
    try:
        lines = await _run_with_blocks(monkeypatch, path, [0.6, 0.6], max_dumps=50)
    finally:
        release.set()
    stalls = [line for line in lines if "event loop stalled" in line]
    assert len(stalls) == 2
    assert "dump 1 of 50 above" in stalls[0]
    assert "no stack dump: the watcher was still reading memory and disk by program for an earlier stall" in stalls[1]


def test_a_failed_memory_write_keeps_the_dump_and_the_recorder(tmp_path, monkeypatch):
    real_write = stall.os.write

    def refuse_memory(fd, data):
        if data.startswith(b"memory by program"):
            raise OSError(28, "No space left on device")
        return real_write(fd, data)

    monkeypatch.setattr(stall, "psutil", _FakePsutil([_FakeProc(1, "node", MB)]))
    monkeypatch.setattr(stall, "os", SimpleNamespace(write=refuse_memory, path=stall.os.path))
    notes: list[str] = []
    text = _drive_watch(monkeypatch, tmp_path / "stderr.txt", [(105.5, 100.0), (205.5, 200.0)], notes=notes)
    assert text.count("event loop stuck") == 2
    assert len(notes) == 2
    for number, note in enumerate(notes, 1):
        assert f"dump {number} of 50 above" in note
        assert "the last memory block could not be written (OSError: [Errno 28] No space left on device)" in note


@pytest.mark.asyncio
async def test_a_stall_dumps_the_blocking_frame_once_and_logs_it(tmp_path, monkeypatch):
    _print_answer_times(monkeypatch)
    path = tmp_path / "stderr.txt"
    lines = await _run_with_blocks(monkeypatch, path, [0.9], max_dumps=50)
    text = path.read_text()
    # One stall of three ticks past the bar still gives exactly one dump.
    assert text.count("event loop stuck") == 1
    assert "_block_the_loop_marker" in text
    assert [line for line in lines if "event loop stalled" in line and "dump 1 of 50 above" in line]


@pytest.mark.asyncio
async def test_dumps_stop_at_the_cap_and_the_stall_line_says_so(tmp_path, monkeypatch):
    path = tmp_path / "stderr.txt"
    lines = await _run_with_blocks(monkeypatch, path, [0.6, 0.6], max_dumps=1)
    assert path.read_text().count("event loop stuck") == 1
    stalls = [line for line in lines if "event loop stalled" in line]
    assert len(stalls) == 2
    assert "dump 1 of 1 above" in stalls[0]
    assert "no stack dump: all 1 dumps for this process are used" in stalls[1]


@pytest.mark.asyncio
async def test_a_stall_the_watcher_never_checks_does_not_point_at_an_earlier_dump(tmp_path, monkeypatch):
    real_watch = stall._watch

    class _StopAfterFirstDump:
        """The watcher's stop event, set as soon as the first dump is written."""

        def __init__(self, beat, stop):
            self.beat, self.stop = beat, stop

        def wait(self, timeout):
            return self.stop.wait(timeout) or self.beat.dumps >= 1

        def is_set(self):
            return self.stop.is_set()

    def watch_until_first_dump(beat, stop, fd, main_ident):
        real_watch(beat, _StopAfterFirstDump(beat, stop), fd, main_ident)

    monkeypatch.setattr(stall, "_watch", watch_until_first_dump)
    path = tmp_path / "stderr.txt"
    lines = await _run_with_blocks(monkeypatch, path, [0.6, 0.6], max_dumps=50)
    assert path.read_text().count("event loop stuck") == 1
    stalls = [line for line in lines if "event loop stalled" in line]
    assert len(stalls) == 2
    assert "dump 1 of 50 above" in stalls[0]
    # The second stall has no dump of its own; its line must not cite the first stall's dump.
    assert "no stack dump: the loop resumed before the watcher's next check" in stalls[1]


@pytest.mark.asyncio
async def test_a_failed_dump_write_is_reported_on_the_stall_line(tmp_path, monkeypatch):
    def refuse(fd, data):
        raise OSError(9, "Bad file descriptor")

    monkeypatch.setattr(stall, "os", SimpleNamespace(write=refuse))
    path = tmp_path / "stderr.txt"
    lines = await _run_with_blocks(monkeypatch, path, [0.6, 0.6], max_dumps=50)
    assert "event loop stuck" not in path.read_text()
    stalls = [line for line in lines if "event loop stalled" in line]
    assert len(stalls) == 2
    assert all("no stack dump: writing one failed (OSError: [Errno 9] Bad file descriptor)" in s for s in stalls)


@pytest.mark.asyncio
async def test_no_stall_writes_nothing_and_cancel_stops_the_watcher(tmp_path, monkeypatch):
    monkeypatch.setattr(stall, "STALL_SECONDS", 0.3)
    monkeypatch.setattr(stall, "TICK_SECONDS", 0.02)
    path = tmp_path / "stderr.txt"
    with path.open("w") as stderr:
        monkeypatch.setattr(sys, "stderr", stderr)
        task = asyncio.create_task(stall.loop_stall_stacks_loop())
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Stopped: a stall after cancel writes no dump.
        _block_the_loop_marker(0.5)
    assert "event loop stuck" not in path.read_text()


@pytest.mark.asyncio
async def test_a_stderr_without_a_file_descriptor_stops_with_one_warning(monkeypatch):
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    lines, handler = _capture_warnings()
    try:
        await asyncio.wait_for(stall.loop_stall_stacks_loop(), 1)
    finally:
        stall.logger.remove(handler)
    assert [line for line in lines if "stall stacks unavailable" in line]


_OWN_LABEL = "loop thread's own stack, dump 1:"


_OWN_BLOCK = f"{_OWN_LABEL}\nStack (most recent call first):"


def _own_block(text: str) -> str:
    """Everything from the labelled block with the loop thread's stack on."""
    return text[text.index(_OWN_BLOCK) :]


def _wait_for_the_whole_answer(monkeypatch) -> None:
    """Make the watcher's waits hang guards, so no load on the machine can cut an answer short."""
    monkeypatch.setattr(stall, "OWN_STACK_WAIT_SECONDS", 30.0)
    monkeypatch.setattr(stall, "OWN_STACK_QUIET_SECONDS", 1.0)


def _wait_until(path, written, what: str) -> None:
    """Block this thread until ``written(log text)`` holds; the 30 s is only a hang guard."""
    hang_guard = time.monotonic() + 30
    while not written(path.read_text()):
        assert time.monotonic() < hang_guard, f"hang guard: {what} was never written"
        time.sleep(0.01)


def _hold_each_stall_until_dumped(monkeypatch, path) -> None:
    """Keep each block of the loop going until that stall's stacks and memory block are in the log."""
    stalls: list[float] = []

    def held_until_dumped(seconds: float) -> None:
        stalls.append(seconds)
        time.sleep(seconds)
        _wait_until(
            path, lambda text: text.count("memory by program at this stall") >= len(stalls), "the stall's dump"
        )

    monkeypatch.setattr(sys.modules[__name__], "_block_the_loop_marker", held_until_dumped)


@pytest.mark.asyncio
async def test_the_loop_thread_s_stack_is_written_when_the_all_threads_dump_is_cut(tmp_path, monkeypatch):
    release = threading.Event()
    # Newer threads are listed first, so more than faulthandler's 100 leave the loop's thread out.
    parked = [threading.Thread(target=release.wait, args=(30,), daemon=True) for _ in range(110)]
    path = tmp_path / "stderr.txt"
    _wait_for_the_whole_answer(monkeypatch)
    _print_answer_times(monkeypatch)
    _hold_each_stall_until_dumped(monkeypatch, path)
    try:
        for thread in parked:
            thread.start()
        await _run_with_blocks(monkeypatch, path, [0.9], max_dumps=50)
    finally:
        release.set()
        for thread in parked:
            thread.join()
    text = path.read_text()
    # The own-stack block comes first; the all-threads dump starts at its first thread's line.
    block = _own_block(text)
    first_thread = re.search(r"^(?:Current thread|Thread) 0x", block, re.MULTILINE).start()
    all_threads = block[first_thread:].split("memory by program", 1)[0]
    assert "held_until_dumped" in block[:first_thread]
    assert "held_until_dumped" not in all_threads
    assert re.search(r"\(dump 1 of 50\) at \d\d:\d\d:\d\d UTC\n", text)


@pytest.mark.asyncio
async def test_a_loop_thread_that_answers_late_is_written_on_a_later_tick(tmp_path, monkeypatch):
    path = tmp_path / "stderr.txt"

    def held_then_answering(seconds: float) -> None:
        # A blocked signal stands in for a system call that a signal cannot interrupt.
        old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGUSR2})
        try:
            time.sleep(seconds)
            _wait_until(
                path,
                lambda text: f"{_OWN_LABEL} the loop thread has not answered yet\n" in text,
                "the 'has not answered yet' line",
            )
            assert "Stack (most recent call first):" not in path.read_text()
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, old)
        # Still the same stall: a later tick of the watcher picks the answer up.
        _wait_until(
            path,
            lambda text: _OWN_BLOCK in text and "held_then_answering" in _own_block(text),
            "the loop thread's block",
        )

    monkeypatch.setattr(sys.modules[__name__], "_block_the_loop_marker", held_then_answering)
    await _run_with_blocks(monkeypatch, path, [0.9], max_dumps=50)
    text = path.read_text()
    assert text.count("not answered yet") == 1
    assert "held_then_answering" in _own_block(text)


@pytest.mark.asyncio
async def test_an_answer_cut_by_a_silence_is_finished_by_a_later_tick(tmp_path, monkeypatch):
    path = tmp_path / "stderr.txt"
    first, rest = "Stack (most recent call first):\n  the first piece\n", "  the rest\n"
    # The test writes the answer itself, so the second piece can be held until the first is in the log.
    monkeypatch.setattr(stall.signal, "pthread_kill", lambda *_: os.write(stall._own_stack_pipe[1], first.encode()))

    def held_between_pieces(seconds: float) -> None:
        time.sleep(seconds)
        _wait_until(path, lambda text: f"{_OWN_LABEL}\n{first}" in text, "the first piece")
        os.write(stall._own_stack_pipe[1], rest.encode())
        _wait_until(path, lambda text: f"{_OWN_LABEL}\n{rest}" in text, "the rest")

    monkeypatch.setattr(sys.modules[__name__], "_block_the_loop_marker", held_between_pieces)
    await _run_with_blocks(monkeypatch, path, [0.6], max_dumps=50)
    assert path.read_text().count(_OWN_LABEL) == 2


@pytest.mark.asyncio
async def test_a_handler_that_cannot_be_registered_costs_only_the_own_stack(tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise RuntimeError("no handler")

    monkeypatch.setattr(stall, "_own_stack_pipe", None)
    monkeypatch.setattr(stall.faulthandler, "register", refuse)
    path = tmp_path / "stderr.txt"
    _hold_each_stall_until_dumped(monkeypatch, path)
    lines = await _run_with_blocks(monkeypatch, path, [0.6, 0.6], max_dumps=50)
    text = path.read_text()
    assert text.count("event loop stuck") == 2
    assert "held_until_dumped" in text
    assert "loop thread's own stack" not in text
    assert len([line for line in lines if "own stack is unavailable (RuntimeError)" in line]) == 1
    assert [line for line in lines if "event loop stalled" in line and "dump 2 of 50 above" in line]


@pytest.mark.asyncio
async def test_a_signal_that_cannot_be_sent_is_said_once_and_dumps_continue(tmp_path, monkeypatch):
    def refuse(*args):
        raise OSError(3, "No such process")

    monkeypatch.setattr(stall.signal, "pthread_kill", refuse)
    path = tmp_path / "stderr.txt"
    _hold_each_stall_until_dumped(monkeypatch, path)
    await _run_with_blocks(monkeypatch, path, [0.6, 0.6], max_dumps=50)
    text = path.read_text()
    assert text.count("own stack is no longer recorded (ProcessLookupError)") == 1
    assert text.count("event loop stuck") == 2
    assert text.count("memory by program at this stall") == 2


@pytest.mark.asyncio
async def test_the_whole_own_stack_is_in_the_log_before_the_all_threads_dump_starts(tmp_path, monkeypatch):
    path = tmp_path / "stderr.txt"
    at_dump_start: list[str] = []
    # Short reads: the answer reaches the watcher in pieces, as it does while the handler is still writing.
    short_reads = SimpleNamespace(
        pipe=os.pipe,
        set_blocking=os.set_blocking,
        close=os.close,
        write=os.write,
        path=os.path,
        read=lambda fd, size: os.read(fd, 8),
    )
    monkeypatch.setattr(stall, "os", short_reads)
    monkeypatch.setattr(stall.faulthandler, "dump_traceback", lambda **_: at_dump_start.append(path.read_text()))
    _wait_for_the_whole_answer(monkeypatch)
    _hold_each_stall_until_dumped(monkeypatch, path)
    await _run_with_blocks(monkeypatch, path, [0.6], max_dumps=50)
    assert len(at_dump_start) == 1
    assert at_dump_start[0].count(_OWN_BLOCK) == 1
    assert "held_until_dumped" in _own_block(at_dump_start[0])


@pytest.mark.asyncio
async def test_no_answer_is_said_before_the_all_threads_dump_starts(tmp_path, monkeypatch):
    path = tmp_path / "stderr.txt"
    at_dump_start: list[str] = []
    monkeypatch.setattr(stall.faulthandler, "dump_traceback", lambda **_: at_dump_start.append(path.read_text()))

    def held_unanswering(seconds: float) -> None:
        old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGUSR2})
        try:
            time.sleep(seconds)
            _wait_until(path, lambda text: "memory by program at this stall" in text, "the stall's dump")
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, old)

    monkeypatch.setattr(sys.modules[__name__], "_block_the_loop_marker", held_unanswering)
    await _run_with_blocks(monkeypatch, path, [0.6], max_dumps=50)
    assert len(at_dump_start) == 1
    assert f"{_OWN_LABEL} the loop thread has not answered yet\n" in at_dump_start[0]


def _disk_readings(monkeypatch, *readings: dict) -> None:
    """Answer each call for a pid's disk counters from the next of ``readings`` that names that pid."""
    monkeypatch.setattr(stall.proc_rusage, "disk_bytes_available", lambda: True)  # CI also runs this on Linux.
    queues: dict[int, list] = {}
    for reading in readings:
        for pid, counters in reading.items():
            queues.setdefault(pid, []).append(counters)
    monkeypatch.setattr(stall.proc_rusage, "disk_bytes", lambda pid: queues[pid].pop(0))


def test_the_disk_block_names_who_read_and_wrote_and_counts_who_could_not_be_compared(monkeypatch):
    staying = [
        _FakeProc(1, "/usr/bin/reader", 0),
        _FakeProc(2, "writer --token=hunter2", 0),
        _FakeProc(3, "idle", 0),
    ]
    _disk_readings(
        monkeypatch,
        {1: (MB, 0), 2: (0, MB), 3: (5, 5), 4: (0, 0)},
        {1: (13 * MB, 0), 2: (0, 5 * MB), 3: (5, 5), 5: (9 * MB, 9 * MB)},
    )
    monkeypatch.setattr(stall, "psutil", _FakePsutil([*staying, _FakeProc(4, "vanishing", 0)]))
    before = stall._disk_sample()
    monkeypatch.setattr(stall, "psutil", _FakePsutil([*staying, _FakeProc(5, "new", 0)]))
    after = stall._disk_sample()
    assert stall._disk_block((10.0, before[1]), (10.5, after[1])).decode() == (
        "disk by program at this stall, over 0.50 s "
        "(3 compared, 1 started in the window, 0 refused, 1 ended or changed name):\n"
        "  read 12.0 MB  pid 1  'reader'\n"
        "  read 9.0 MB  pid 5  'new' (started in this window)\n"
        "  written 9.0 MB  pid 5  'new' (started in this window)\n"
        "  written 4.0 MB  pid 2  'writer --token='\n"
    )


def test_a_program_that_started_inside_the_window_is_listed_with_all_it_moved():
    idle = ("idle", (7, 7))
    block = stall._disk_block((0.0, {1: idle}), (1.0, {1: idle, 2: ("new", (0, 900 * MB))})).decode()
    assert "(1 compared, 1 started in the window, 0 refused, 0 ended or changed name)" in block
    assert block.splitlines()[1:] == ["  written 900.0 MB  pid 2  'new' (started in this window)"]


def test_the_disk_block_lists_at_most_five_each_largest_first():
    first = {pid: ("p", (0, 0)) for pid in range(1, 8)}
    second = {pid: ("p", (pid * MB, (8 - pid) * MB)) for pid in range(1, 8)}
    lines = stall._disk_block((0.0, first), (1.0, second)).decode().splitlines()[1:]
    assert [int(line.split()[4]) for line in lines] == [7, 6, 5, 4, 3, 1, 2, 3, 4, 5]


def test_the_disk_block_says_in_one_line_that_nothing_moved_or_could_be_compared():
    still = {1: ("idle", (7, 7))}
    assert stall._disk_block((0.0, still), (1.0, still)).decode().splitlines()[1:] == ["  no program read or wrote"]
    refused = {1: ("other", None)}
    assert stall._disk_block((0.0, refused), (1.0, refused)).decode().splitlines() == [
        "disk by program at this stall, over 1.00 s "
        "(0 compared, 0 started in the window, 1 refused, 0 ended or changed name):",
        "  no program could be compared",
    ]


def _drive_watch(monkeypatch, path, ticks: list[tuple[float, float]], *, beat=None, now=None, notes=None) -> str:
    """Run ``_watch`` on this thread, one tick per (clock, loop's stamp) pair, and return what it wrote.

    The clock stands still between ticks and the bars are the shipped ones, so the machine's load changes nothing.
    ``now`` is the clock, for a fake that takes time; ``notes`` gets the resume line's note after each tick
    that follows a dump.
    """
    now = [100.0] if now is None else now
    clock = SimpleNamespace(monotonic=lambda: now[0], strftime=time.strftime, gmtime=time.gmtime)
    monkeypatch.setattr(stall, "time", clock)
    beat = stall._Beat() if beat is None else beat
    pending = list(ticks)

    def wait(_timeout) -> bool:
        if notes is not None and beat.dumps:
            notes.append(stall._dump_note(beat, beat.at))
        if not pending:
            return True
        now[0], beat.at = pending.pop(0)
        return False

    with path.open("w") as log:
        stall._watch(beat, SimpleNamespace(wait=wait, is_set=lambda: False), log.fileno(), threading.get_ident())
    return path.read_text()


def test_the_disk_window_starts_at_the_first_late_tick_and_ends_at_the_dump(tmp_path, monkeypatch):
    monkeypatch.setattr(stall, "psutil", _FakePsutil([_FakeProc(1, "node", MB)]))
    _disk_readings(monkeypatch, {1: (0, 0)}, {1: (3 * MB, 0)})
    ticks = [(101.5, 100.0), (102.5, 100.0), (103.5, 100.0), (104.5, 100.0), (105.5, 100.0)]
    text = _drive_watch(monkeypatch, tmp_path / "stderr.txt", ticks)
    block = "disk by program at this stall, over 3.00 s (1 compared, 0 started in the window, 0 refused, 0 ended or changed name):\n  read 3.0 MB  pid 1  'node'\n"
    assert text.endswith(block)
    assert text.index("memory by program at this stall") < text.index(block)


@pytest.mark.parametrize(
    "ticks",
    [
        [(105.5, 100.0)],  # The watcher first sees the stall past the dump's bar.
        [(102.5, 100.0), (109.5, 104.0)],  # The only first reading belongs to an earlier stamp.
    ],
)
def test_a_dump_without_a_first_disk_reading_for_its_stall_says_so(tmp_path, monkeypatch, ticks):
    monkeypatch.setattr(stall, "psutil", _FakePsutil([_FakeProc(1, "node", MB)]))
    _disk_readings(monkeypatch, {1: (0, 0)})
    text = _drive_watch(monkeypatch, tmp_path / "stderr.txt", ticks)
    assert text.endswith("disk by program at this stall: no earlier reading to compare with\n")
    assert text.count("disk by program") == 1


def test_a_late_stamp_that_recovers_before_the_dump_writes_nothing(tmp_path, monkeypatch):
    fake = _FakePsutil([_FakeProc(1, "node", MB)])
    monkeypatch.setattr(stall, "psutil", fake)
    _disk_readings(monkeypatch, {1: (0, 0)})
    assert _drive_watch(monkeypatch, tmp_path / "stderr.txt", [(102.5, 100.0), (103.5, 103.4)]) == ""
    assert len(fake.iter_idents) == 1  # The late tick was read once; the recovered one not at all.


def test_a_disk_reader_that_raises_keeps_the_stacks_and_the_memory_block(tmp_path, monkeypatch):
    def refuse(pid):
        raise RuntimeError("/a/private/path")

    monkeypatch.setattr(stall.proc_rusage, "disk_bytes_available", lambda: True)
    monkeypatch.setattr(stall.proc_rusage, "disk_bytes", refuse)
    monkeypatch.setattr(stall, "psutil", _FakePsutil([_FakeProc(1, "node", MB)]))
    text = _drive_watch(monkeypatch, tmp_path / "stderr.txt", [(102.5, 100.0), (105.5, 100.0)])
    assert "event loop stuck 5.5 s" in text
    assert "most recent call first" in text
    assert "memory by program at this stall (1 read, 0 not readable):" in text
    assert "disk by program at this stall could not be read (RuntimeError)" in text
    assert "/a/private/path" not in text


def test_the_disk_block_follows_the_memory_block_and_a_failed_write_is_said(tmp_path, monkeypatch):
    real_write = stall.os.write
    attempted: list[bytes] = []

    def refuse_disk(fd, data):
        attempted.append(data)
        if data.startswith(b"disk by program"):
            raise OSError(28, "No space left on device")
        return real_write(fd, data)

    monkeypatch.setattr(stall, "psutil", _FakePsutil([_FakeProc(1, "node", MB)]))
    monkeypatch.setattr(stall, "os", SimpleNamespace(write=refuse_disk, path=stall.os.path))
    _disk_readings(monkeypatch, {1: (0, 0)}, {1: (0, 0)})
    beat = stall._Beat()
    _drive_watch(monkeypatch, tmp_path / "stderr.txt", [(102.5, 100.0), (105.5, 100.0)], beat=beat)
    blocks = [data.split(b" by program")[0] for data in attempted if b" by program at this stall" in data]
    assert blocks == [b"memory", b"disk"]
    assert beat.disk_error == "OSError: [Errno 28] No space left on device"
    note = stall._dump_note(beat, 100.0)
    assert "the last disk block could not be written (OSError: [Errno 28] No space left on device)" in note


def test_a_dump_lost_to_the_first_disk_reading_is_said_on_the_stall_line(tmp_path, monkeypatch):
    now, beat = [100.0], stall._Beat()
    during: list[str] = []

    def slow(_pid):
        now[0] += 8.0  # The walk ends 10.5 s into a stall the loop left at 10 s.
        during.append(stall._stack_note(beat, 100.0))
        return (0, 0)

    monkeypatch.setattr(stall, "psutil", _FakePsutil([_FakeProc(1, "node", MB)]))
    monkeypatch.setattr(stall.proc_rusage, "disk_bytes_available", lambda: True)
    monkeypatch.setattr(stall.proc_rusage, "disk_bytes", slow)
    assert _drive_watch(monkeypatch, tmp_path / "stderr.txt", [(102.5, 100.0)], beat=beat, now=now) == ""
    line = "no stack dump: the watcher was still taking this stall's first disk reading"
    assert during == [line]  # The loop resumes while the walk is still running,
    assert stall._stack_note(beat, 100.0) == line  # or after it.


def test_without_disk_counters_a_stall_record_has_no_disk_reading_or_line(tmp_path, monkeypatch):
    fake = _FakePsutil([_FakeProc(1, "node", MB)])
    monkeypatch.setattr(stall, "psutil", fake)
    monkeypatch.setattr(stall.proc_rusage, "disk_bytes_available", lambda: False)
    text = _drive_watch(monkeypatch, tmp_path / "stderr.txt", [(102.5, 100.0), (105.5, 100.0)])
    assert "most recent call first" in text
    assert "memory by program at this stall (1 read, 0 not readable):" in text
    assert "disk by program" not in text
    assert len(fake.iter_idents) == 1  # The memory block's walk only.
