"""State owned by the parent for one pool worker, and the pool's errors."""
import asyncio
import os
from pathlib import Path
from dataclasses import dataclass, field
from enum import Enum, auto


def core_ceiling() -> int:
    # Approved on-demand pool sizing: two workers on eight cores, at most six
    # on 32 cores (design suggestion 42cda07d).
    return max(1, min(6, (os.cpu_count() or 1) // 4))


def worker_environment() -> dict[str, str]:
    """Pass only the environment a worker needs, never bearer credentials."""
    allowed = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL")
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    backend = str(Path(__file__).resolve().parent.parent)
    paths = [backend, *os.environ.get("PYTHONPATH", "").split(os.pathsep)]
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(path for path in paths if path))
    env["PYTHONUNBUFFERED"] = "1"
    if os.environ.get("CORSIA_TEST_MODE") == "1":
        env["CORSIA_TEST_MODE"] = "1"
    return env


class PoolError(RuntimeError):
    pass


class PoolClosed(PoolError):
    pass


class WorkerFailed(PoolError):
    pass


class PoolSaturated(PoolError):  # every slot busy and the caller asked not to wait
    pass


class WorkerState(Enum):
    STARTING = auto()
    BUSY = auto()
    IDLE = auto()
    REAPING = auto()
    REAP_FAILED = auto()


@dataclass
class Worker:
    """Own a child and its lifecycle.

    STARTING -> BUSY on readiness; IDLE -> BUSY on assignment.
    BUSY -> IDLE on result; live states -> REAPING on exit or close.
    REAPING -> removed on confirmed exit, or REAP_FAILED on cleanup failure.
    REAP_FAILED retains capacity until shutdown retries and confirms exit.
    """
    proc: asyncio.subprocess.Process
    state: WorkerState = WorkerState.STARTING
    io: asyncio.Task | None = None
    timer: asyncio.Task | None = None
    reaper: asyncio.Task | None = None
    stderr: asyncio.Task | None = None
    error_detail: str = ""
    error_reported: asyncio.Event = field(default_factory=asyncio.Event)
