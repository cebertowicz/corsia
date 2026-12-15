"""The stall recorder writes every thread's stack while the loop is stuck, once per stall, logs it, and honors its cap."""

import asyncio
import io
import sys
import time
from types import SimpleNamespace

import pytest

from infra import loop_stall_stacks as stall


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


@pytest.mark.asyncio
async def test_a_stall_dumps_the_blocking_frame_once_and_logs_it(tmp_path, monkeypatch):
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
