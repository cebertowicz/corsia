"""Small filesystem durability primitives shared by atomic writers.

Standard library only: never import from the project. The tool layer imports
``infra.api_token_file``, which writes through this module, and the desktop
launcher copies this file into the app bundle beside ``platform_paths``.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import sys
from uuid import uuid4

_CREATE_NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
_BESIDE = re.compile(r"\..+\.[0-9a-f]{32}\.tmp", re.DOTALL)


def fsync_directory(path: Path) -> None:
    """Persist directory-entry changes before an atomic writer returns."""
    if sys.platform.startswith("win"):
        return
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def fsync_file(path: Path) -> None:
    """Flush a file's written bytes to disk, whichever process or library wrote them."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def beside(path: Path) -> Path:
    """A new hidden name beside ``path`` for a temporary copy of it."""
    return path.with_name(f".{path.name}.{uuid4().hex}.tmp")


def is_beside(name: str) -> bool:
    """Whether a file has a name :func:`beside` gives, so a crash or a failed save may have left it."""
    return _BESIDE.fullmatch(name) is not None


def stage_beside(path: Path, data: bytes, *, mode: int | None = None) -> Path:
    """Write and flush ``data`` to a temporary file beside ``path``, for the caller to rename over it.

    It is created new and never through an existing name or link. With ``mode`` None it gets the
    umask's default, as ``open(path, "w")`` would; otherwise it is created owner-only and set to
    ``mode`` before any byte is written. A failure leaves no temporary file.
    """
    staged = beside(path)
    descriptor = os.open(staged, _CREATE_NEW, 0o666 if mode is None else 0o600)
    try:
        try:
            if mode is not None:
                os.fchmod(descriptor, mode)
            view = memoryview(data)
            while view:
                view = view[os.write(descriptor, view):]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return staged


def write_atomic(path: Path, data: bytes, *, mode: int | None = None) -> None:
    """Replace ``path`` with ``data``: a reader sees the old bytes or the new, never part.

    The bytes go to a temporary file first, with ``mode`` as :func:`stage_beside` applies it.

    The file and its folder's entries are flushed with plain ``os.fsync`` before this
    returns, so the write survives a process or kernel crash but not every power loss
    (macOS ``F_FULLFSYNC`` is not used; it costs tens of milliseconds per call on APFS).
    A failure before the rename leaves ``path`` unchanged and no temporary file. A
    failed folder flush after the rename is raised, and ``path`` then holds the new bytes.
    """
    staged = stage_beside(path, data, mode=mode)
    try:
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)
    fsync_directory(path.parent)
