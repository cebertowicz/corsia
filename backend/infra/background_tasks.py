"""The process's background-task keeper: retained detached work, drained at shutdown.

Strong references keep detached provider work alive through completion. A
finished task is discarded here and its failure logged once. At shutdown
``drain`` cancels and joins whatever the ordered shutdown owners left, so no
tracked task outlives the storage teardown that follows it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

from loguru import logger

from app_shutdown_join import join_cleanup


class _TaskSet(set[asyncio.Task[Any]]):
    """A set whose iteration reads a snapshot, so another loop's thread may add or discard.

    A task on another loop is tracked and finished on that loop's thread, so the set can
    change size mid-iteration. ``set.copy`` takes the whole copy in one step (under the
    GIL, or the set's own lock on a free-threaded build); a Python-level loop does not.
    """

    def __iter__(self) -> Iterator[asyncio.Task[Any]]:
        return set.__iter__(self.copy())


# Strong references keep detached provider work alive through completion.
background_tasks: set[asyncio.Task[Any]] = _TaskSet()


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
    return sum(1 for task in background_tasks if not task.done() and not _stranded(task))


def _drop(task: asyncio.Task[Any]) -> None:
    background_tasks.discard(task)
    logger.warning("Dropped background task stranded on a closed loop: {}", task.get_name())


def _drop_stranded() -> None:
    """Stop tracking tasks stranded on a closed loop, naming each one dropped."""
    for task in [task for task in background_tasks if _stranded(task)]:
        _drop(task)


def _cancel_on_other_loops(running: asyncio.AbstractEventLoop) -> None:
    """Ask each task on another, still-open loop to cancel there; this loop cannot join it.

    A loop that closes after the stranded check refuses the call; its task is stranded.
    """
    for task in background_tasks:
        if task.done() or task.get_loop() is running:
            continue
        try:
            task.get_loop().call_soon_threadsafe(task.cancel)
        except RuntimeError:
            _drop(task)
            continue
        logger.warning("Background task on another loop was asked to cancel, not joined: {}", task.get_name())


async def drain() -> None:
    """Cancel and join everything still tracked; repeat so late starters are caught.

    A cancelled task's ``CancelledError``, and an exception its own observer
    already logged, are not drain failures. A loop can join only its own tasks:
    a task stranded on a closed loop is dropped with a warning, and a task on
    another open loop is asked to cancel there with a warning, neither joined.
    A cancellation delivered to this drain is deferred to the end, like every
    other shutdown owner defers it, and re-raised after the last pass. No time
    bound of any kind: a task started during a pass is caught by the next one.
    """
    running = asyncio.get_running_loop()
    pending_cancel: asyncio.CancelledError | None = None
    _drop_stranded()
    _cancel_on_other_loops(running)
    while tasks := tuple(task for task in background_tasks if not task.done() and task.get_loop() is running):
        for task in tasks:
            task.cancel()
        _, pass_cancel = await join_cleanup(tasks)
        if pass_cancel is not None:
            pending_cancel = pending_cancel or pass_cancel
    if pending_cancel is not None:
        raise pending_cancel
