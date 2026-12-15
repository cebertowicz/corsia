"""The stall recorder writes every thread's stack while the loop is stuck, logs the stall, and stops at its cap."""

import asyncio
import io
import sys
import time

import pytest

from infra import loop_stall_stacks as stall


def _block_the_loop_marker(seconds: float) -> None:
    time.sleep(seconds)


def _capture_warnings():
    lines: list[str] = []
    handler = stall.logger.add(lambda message: lines.append(str(message)), level="WARNING")
    return lines, handler


@pytest.mark.asyncio
async def test_a_stall_dumps_the_blocking_frame_logs_it_and_stops_at_the_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(stall, "STALL_SECONDS", 0.3)
    monkeypatch.setattr(stall, "TICK_SECONDS", 0.05)
    monkeypatch.setattr(stall, "MAX_DUMPS", 1)
    path = tmp_path / "stderr.txt"
    with path.open("w") as stderr:
        monkeypatch.setattr(sys, "stderr", stderr)
        lines, handler = _capture_warnings()
        try:
            task = asyncio.create_task(stall.loop_stall_stacks_loop())
            await asyncio.sleep(0.1)
            _block_the_loop_marker(0.6)
            await asyncio.wait_for(task, 2)
        finally:
            stall.logger.remove(handler)
    text = path.read_text()
    assert text.count("Timeout (") == 1
    assert "_block_the_loop_marker" in text
    assert [line for line in lines if "event loop stalled" in line and "dump 1 of 1" in line]


@pytest.mark.asyncio
async def test_no_stall_writes_nothing_and_cancel_disarms(tmp_path, monkeypatch):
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
        # Disarmed: a stall after cancel writes no dump.
        _block_the_loop_marker(0.5)
    assert "Timeout (" not in path.read_text()


@pytest.mark.asyncio
async def test_a_stderr_without_a_file_descriptor_stops_with_one_warning(monkeypatch):
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    lines, handler = _capture_warnings()
    try:
        await asyncio.wait_for(stall.loop_stall_stacks_loop(), 1)
    finally:
        stall.logger.remove(handler)
    assert [line for line in lines if "stall stacks unavailable" in line]
