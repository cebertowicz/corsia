"""The private log a finished foreground process group leaves under the process owner's state directory."""

from __future__ import annotations

import os
from pathlib import Path


def write_foreground_log(log_path: Path, stdout: bytes, stderr: bytes, *, max_bytes: int) -> None:
    """Write the group's output once, capped at ``max_bytes``; the file must not exist yet."""
    payload = stdout + (b"\nSTDERR:\n" + stderr if stderr else b"")
    descriptor = os.open(
        log_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600,
    )
    with os.fdopen(descriptor, "wb") as log_file:
        log_file.write(payload[: max_bytes])
