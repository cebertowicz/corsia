"""Detached continuation scheduling after a restart hold is released."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Iterable
from typing import Any

from loguru import logger

from infra.background_tasks import track_background_task

_RESUME_THREAD = "restart_resumption:resume_thread"


def resume_threads_detached(
    thread_ids: Iterable[str],
    drive_thread: Callable[[str], Coroutine[Any, Any, object]],
) -> None:
    """Resume continued threads without holding the release caller open."""
    for thread_id in thread_ids:
        task: asyncio.Task[object] = asyncio.create_task(
            drive_thread(thread_id), name=_RESUME_THREAD
        )
        track_background_task(task)
        task.add_done_callback(_log_resume_failure)


def _log_resume_failure(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    failure = task.exception()
    if failure is not None:
        logger.opt(exception=failure).error("restart resume failed after abort")


def idle_threads_with_held_input(connection, thread_id: str | None = None) -> tuple[str, ...]:
    """Idle threads whose queued input waited out the hold (a Turn ended during steering)."""
    rows = connection.execute(
        "SELECT DISTINCT m.thread_id FROM messages AS m "
        "WHERE m.delivery_state='queued' AND m.input_order IS NOT NULL "
        "AND m.active_turn_id IS NULL AND (? IS NULL OR m.thread_id=?) AND NOT EXISTS ("
        "SELECT 1 FROM active_turns AS t WHERE t.thread_id=m.thread_id "
        "AND t.status='running') ORDER BY m.thread_id",
        (thread_id, thread_id),
    ).fetchall()
    return tuple(str(row["thread_id"]) for row in rows)
