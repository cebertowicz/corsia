"""Shutdown ends every live fork, even when one fork's shutdown write is refused."""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import replace

import pytest

from core import fork_runtime
from core.checkpoint_fork_kind import CHECKPOINT_KIND


@pytest.mark.asyncio
async def test_a_refused_shutdown_write_still_ends_every_fork(monkeypatch):
    monkeypatch.setattr(fork_runtime, "handles", {})
    handled: list[str] = []
    ended: list[str] = []
    closing = asyncio.Event()

    async def shutdown_handler(fork_id: str) -> None:
        handled.append(fork_id)
        if fork_id != "last":
            raise sqlite3.OperationalError(f"{fork_id} is locked")
        closing.set()

    async def fork(fork_id: str, cancel_event: asyncio.Event) -> None:
        await cancel_event.wait()
        await closing.wait()
        ended.append(fork_id)

    kind = replace(CHECKPOINT_KIND, shutdown_handler=shutdown_handler)
    tasks = []
    for fork_id in ("first", "second", "last"):
        cancel_event = asyncio.Event()
        tasks.append(asyncio.create_task(fork(fork_id, cancel_event)))
        fork_runtime.handles[fork_id] = fork_runtime.ForkHandle(
            task=tasks[-1], cancel_event=cancel_event, thread_id="thread", kind=kind,
        )
    try:
        with pytest.raises(sqlite3.OperationalError, match="first is locked"):
            await fork_runtime.shutdown_forks()
        assert handled == ["first", "second", "last"]
        assert sorted(ended) == ["first", "last", "second"]
    finally:
        closing.set()
        await asyncio.gather(*tasks, return_exceptions=True)
