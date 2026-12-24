"""Hand a due cleanup to a low-priority child beside the nightly scheduler."""

from __future__ import annotations

import asyncio
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys

from loguru import logger

from core.file_cleanup_state import failure_category
from infra.db_async import run_read

_TASK: asyncio.Task | None = None


def _needs_worker(recovery_only: bool) -> bool:
    from infra.database import get_db
    from jobs.file_cleanup_run import needs_worker

    return needs_worker(get_db(), datetime.now().astimezone(), recovery_only=recovery_only)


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
    try:
        from infra import config

        process = await asyncio.create_subprocess_exec(
            sys.executable, *flags, "-m", "jobs.file_cleanup_job", *mode,
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "CORSIA_WORKSPACE": str(config.WORKSPACE), "CORSIA_STATE_DIR": str(config.STATE_ROOT)},
        )
        if await process.wait() != 0:
            logger.warning("file cleanup worker stopped: {}", failure_category(RuntimeError()))
    except Exception as error:
        logger.warning("file cleanup worker failed: {}", failure_category(error))


def lower_disk_priority() -> None:
    """Set process-wide background I/O policy on the child's platform."""
    if sys.platform == "darwin":
        import ctypes

        disk, process, throttle = 0, 0, 3  # IOPOL_TYPE_DISK, IOPOL_SCOPE_PROCESS, IOPOL_THROTTLE
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.setiopolicy_np(disk, process, throttle) != 0:
            raise OSError(ctypes.get_errno(), "disk priority refused")
    elif sys.platform == "linux":
        subprocess.run(["ionice", "-c", "3", "-p", str(os.getpid())], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main() -> int:
    from infra.agent_pool_child import lower_priority

    if lower_priority() != "lowered":
        logger.warning("file cleanup worker CPU priority: {}", failure_category(OSError()))
    try:
        lower_disk_priority()
    except Exception as error:
        logger.warning("file cleanup worker disk priority: {}", failure_category(error))
    try:
        from infra.database import get_db
        from jobs.file_cleanup_run import run_once

        run_once(get_db(), recovery_only="--recover" in sys.argv[1:])
    except Exception as error:
        logger.warning("file cleanup worker: {}", failure_category(error))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
