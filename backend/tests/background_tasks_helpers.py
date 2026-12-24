"""Shared by the tests that read or drain the process's background-task keeper."""

import asyncio

import pytest
from loguru import logger

from infra.background_tasks import background_tasks, drain

# A hang guard, not a latency budget: each guarded wait is one cross-thread cancel
# round trip or a loop stop and join, measured at 18 ms worst of 200 unloaded (stop
# and join under 1 ms), or a task the code under test just scheduled on this loop
# reaching its first await, a few loop iterations with no I/O. 20 s matches
# test_app_lifecycle_shutdown's hang guard and leaves a busy CI host three orders of
# magnitude of room.
_HANG_GUARD_SECONDS = 20


@pytest.fixture
async def drained():
    """Drain whatever this test tracked, so the process keeper is left as found."""
    yield
    await drain()


@pytest.fixture
def warnings_logged():
    """The keeper's warning lines, captured from loguru."""
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="WARNING")
    yield lines
    logger.remove(sink)


def _tracked(name: str) -> list[asyncio.Task]:
    """The keeper's tasks of this exact name on this test's loop."""
    loop = asyncio.get_running_loop()
    return [task for task in background_tasks.copy() if task.get_name() == name and task.get_loop() is loop]


def release_detached_tasks() -> list[asyncio.Task]:
    """The release-detached tasks the keeper holds for this loop.

    A release hands the resumed threads and the failed-update notice to the
    keeper, so the readers of the old shared set wait on both names. Each name
    comes from its production constant; the keeper is process-wide, so the
    name and the loop are what make the reading this test's own.
    """
    from automation.restart_resumption import _RESUME_THREAD
    from automation.update_failure_notice import _FAILED_UPDATE_NOTICE

    loop = asyncio.get_running_loop()
    return [
        task for task in background_tasks.copy()
        if task.get_name() in {_RESUME_THREAD, _FAILED_UPDATE_NOTICE} and task.get_loop() is loop
    ]


def webhook_dispatch_tasks() -> list[asyncio.Task]:
    """The GitHub webhook dispatch tasks the keeper holds for this loop.

    Each is named per delivery, after ``github_webhook:dispatch:``. The keeper is
    process-wide, so the name and the loop are what make the reading this test's own.
    """
    loop = asyncio.get_running_loop()
    return [
        task for task in background_tasks.copy()
        if task.get_name().startswith("github_webhook:dispatch:") and task.get_loop() is loop
    ]
