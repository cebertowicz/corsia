"""The process's background-task keeper: retained detached work, drained at shutdown.

Strong references keep detached provider work alive through completion. A
finished task is discarded here and its failure logged once. At shutdown
``drain`` cancels and joins whatever the ordered shutdown owners left, so no
tracked task outlives the storage teardown that follows it.
"""

from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger

from app_shutdown_join import join_cleanup

# Strong references keep detached provider work alive through completion.
background_tasks: set[asyncio.Task[Any]] = set()


def _observe_background_task(task: asyncio.Task[Any]) -> None:
    background_tasks.discard(task)
    if task.cancelled():
        return
    try:
        error = task.exception()
    except (asyncio.CancelledError, RuntimeError):
        return
    if error is not None:
        coroutine = task.get_coro()
        coroutine_name = getattr(coroutine, "__qualname__", None) or "<unknown>"
        logger.opt(exception=error).error(
            "Background task failed (task={}, coroutine={})",
            task.get_name(),
            coroutine_name,
        )


def track_background_task(task: asyncio.Task[Any]) -> None:
    """Retain detached work and observe its terminal failure."""
    background_tasks.add(task)
    task.add_done_callback(_observe_background_task)


def _stranded(task: asyncio.Task[Any]) -> bool:
    """A pending task whose loop has closed: it can never run, finish, be cancelled or joined."""
    return not task.done() and task.get_loop().is_closed()


def remaining() -> int:
    """Tracked tasks still running: the residue the shutdown drain must join."""
    return sum(1 for task in background_tasks if not task.done() and not task.get_loop().is_closed())


async def drain() -> None:
    """Cancel and join everything still tracked; repeat so late starters are caught.

    A cancelled task's ``CancelledError``, and an exception its own observer
    already logged, are not drain failures. A task stranded on a closed loop
    (only a test's earlier loop can close under a live process) is dropped, not
    joined. A cancellation delivered to this drain is deferred to the end, like
    every other shutdown owner defers it, and re-raised after the last pass. No time bound of any kind: a task
    started during a pass is caught by the next one.
    """
    pending_cancel: asyncio.CancelledError | None = None
    background_tasks.difference_update([task for task in background_tasks if _stranded(task)])
    while tasks := tuple(task for task in background_tasks if not task.done()):
        for task in tasks:
            task.cancel()
        _, pass_cancel = await join_cleanup(tasks)
        if pass_cancel is not None:
            pending_cancel = pending_cancel or pass_cancel
    if pending_cancel is not None:
        raise pending_cancel
