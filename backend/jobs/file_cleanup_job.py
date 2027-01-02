"""Hand a due cleanup to a low-priority child beside the nightly scheduler."""

from __future__ import annotations

import asyncio
from datetime import datetime
import os
from pathlib import Path
import sys
from threading import Thread

from loguru import logger

from core.file_cleanup_state import failure_category
from infra.db_async import run_in_db, run_read

_TASK: asyncio.Task | None = None
#: What the worker ends with by itself: done, or a failure it has recorded and logged, or the app closing.
_ENDED = (0, 1)


def _needs_worker(recovery_only: bool) -> bool:
    from infra.database import get_db
    from jobs.file_cleanup_run import needs_worker

    return needs_worker(get_db(), datetime.now().astimezone(), recovery_only=recovery_only)


def _record_crash(began: datetime) -> None:
    from core.file_cleanup_start import record_crash
    from infra.database import get_db

    record_crash(get_db(), began)


async def start_if_due(*, recovery_only: bool = False) -> None:
    """Check cheaply off the loop. The child rechecks schedule and claims under the lock."""
    global _TASK
    if _TASK is not None and not _TASK.done():
        return
    try:
        if await run_read(_needs_worker, recovery_only) and (_TASK is None or _TASK.done()):
            _TASK = asyncio.create_task(_launch(recovery_only), name="nightly-file-cleanup")
    except Exception as error:
        logger.warning("file cleanup scheduling: {}", failure_category(error))


async def _launch(recovery_only: bool) -> None:
    flags = ["-X", "gil=0"] if hasattr(sys, "_is_gil_enabled") and not sys._is_gil_enabled() else []
    mode = ["--recover"] if recovery_only else []
    began = datetime.now().astimezone()
    try:
        from infra import config

        process = await asyncio.create_subprocess_exec(
            sys.executable, *flags, "-m", "jobs.file_cleanup_job", *mode,
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "CORSIA_WORKSPACE": str(config.WORKSPACE), "CORSIA_STATE_DIR": str(config.STATE_ROOT)},
            stdin=asyncio.subprocess.PIPE,
        )
        assert process.stdin is not None
        try:
            if (status := await process.wait()) != 0:
                logger.warning("file cleanup worker stopped with exit status {}", status)
            if status not in _ENDED:
                await run_in_db(_record_crash, began)
        finally:
            process.stdin.close()
    except Exception as error:
        logger.warning("file cleanup worker failed: {}", failure_category(error))


def _exit_when_parent_closes() -> None:
    """The app keeps stdin open without writing. Recovery settles any interrupted removal."""
    try:
        while os.read(0, 1):
            pass
    finally:
        os._exit(1)


def main() -> int:
    from infra.agent_pool_child import lower_priority

    if (priority := lower_priority()) != "lowered":
        logger.warning("file cleanup worker CPU priority: {}", priority)
    try:
        from infra.database import get_db
        from jobs.file_cleanup_run import run_once

        run_once(get_db(), recovery_only="--recover" in sys.argv[1:])
    except Exception as error:
        logger.warning("file cleanup worker: {}", failure_category(error))
        return 1
    return 0


if __name__ == "__main__":
    from infra.log_locals import drop_traceback_locals

    drop_traceback_locals()
    Thread(target=_exit_when_parent_closes, name="file-cleanup-parent", daemon=True).start()
    sys.exit(main())
