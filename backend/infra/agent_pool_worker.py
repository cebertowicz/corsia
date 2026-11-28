"""State owned by the parent for one pool worker, and the frames it sends."""
import asyncio
import json
import os
from pathlib import Path
import struct
from dataclasses import dataclass, field
from enum import Enum, auto

from infra.agent_pool_child import MAX_FRAME


def worker_environment() -> dict[str, str]:
    """Pass only the environment a worker needs, never bearer credentials."""
    # The runtime roots are paths, not credentials; with HOME they let a DB-backed
    # operation resolve the same state the server did (it still checks the file).
    allowed = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL",
               "HOME", "CORSIA_WORKSPACE", "CORSIA_STATE_DIR")
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
    env["PYTHONUNBUFFERED"] = "1"
    if os.environ.get("CORSIA_TEST_MODE") == "1":
        env["CORSIA_TEST_MODE"] = "1"
    return env


def encode_frame(value: dict) -> bytes:
    try:
        data = json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
    except (TypeError, ValueError) as exc:
        raise ValueError("payload must be JSON") from exc
    if not data or len(data) > MAX_FRAME:
        raise ValueError("invalid frame size")
    return struct.pack("!I", len(data)) + data


def running_loop():
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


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
