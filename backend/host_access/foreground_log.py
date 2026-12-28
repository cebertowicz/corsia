"""The private log a finished foreground process group leaves under the process owner's state directory."""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from infra.db_async import run_off_db

if TYPE_CHECKING:
    from host_access.processes import _RuntimeProcess


def prepare_log_path(process_dir: Path, handle: str, finished: Iterable[Path]) -> Path:
    """Blocking. Delete the ``finished`` commands' logs and return where ``handle``'s log goes, its folder private."""
    for log_path in finished:
        log_path.unlink(missing_ok=True)
    process_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(process_dir, 0o700)
    return process_dir / f"{handle}.log"


def write_foreground_log(log_path: Path, stdout: bytes, stderr: bytes, *, max_bytes: int) -> None:
    """Blocking. Write the group's output once, capped at ``max_bytes``; the file must not exist yet."""
    payload = stdout + (b"\nSTDERR:\n" + stderr if stderr else b"")
    descriptor = os.open(
        log_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600,
    )
    with os.fdopen(descriptor, "wb") as log_file:
        log_file.write(payload[: max_bytes])


@contextmanager
def log_pending(runtime: _RuntimeProcess) -> Iterator[None]:
    """Keep the command's record while its log may still be written, so pruning never misses the file."""
    runtime.log_pending = True
    try:
        yield
    finally:
        runtime.log_pending = False


async def write_then_finish(
    runtime: _RuntimeProcess, stdout: bytes, stderr: bytes, *, max_bytes: int,
    finish: Callable[[_RuntimeProcess], Awaitable[bool]] | None,
) -> bool | Exception:
    """Write the log, then ``finish`` the record; run it shielded, so a cancel never leaves one without the other.

    A failed write still runs ``finish``, so the record settles and leftover children are checked
    even when the log could not be written. A failure is returned, not raised, so a cancel that
    arrives meanwhile still ends the command as cancelled. When both the write and ``finish``
    fail, ``finish``'s error is returned with the write error as a note: a program that
    survived cleanup matters more than a lost log, and keeps its own cause. When only the write
    failed, its error also says if programs the command left running were stopped.
    """
    write_error: Exception | None = None
    try:
        await run_off_db(write_foreground_log, runtime.record.log_path, stdout, stderr, max_bytes=max_bytes)
    except Exception as exc:
        logger.warning("managed process {} log write failed: {!r}", runtime.record.handle, exc)
        write_error = exc
    if finish is None:
        return write_error if write_error is not None else False
    try:
        settled = await finish(runtime)
    except Exception as exc:
        if write_error is not None:
            exc.add_note(f"The command's log write had already failed: {write_error!r}")
        logger.opt(exception=exc).warning("managed process {} did not settle", runtime.record.handle)
        return exc
    if write_error is not None and settled:
        stopped = RuntimeError(
            f"{write_error}. Undeclared background work remained after the command exited and was stopped."
        )
        stopped.__cause__ = write_error
        return stopped
    return write_error if write_error is not None else settled
