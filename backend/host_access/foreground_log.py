"""The private log a finished foreground process group leaves under the process owner's state directory."""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path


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
