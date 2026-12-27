"""Writes a document's bytes to disk, for a plain save and for the live lane. Neither validates or registers."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import logging
import os
from pathlib import Path

from doceditor.document_save_errors import CREATE_FAILED_MESSAGE, WRITE_FAILED_MESSAGE, DocumentSaveError

_log = logging.getLogger(__name__)


def stage_path(path: Path) -> Path:
    """Where a replacement's bytes wait beside the document; a name too long to extend is hashed."""
    name = path.name if len(os.fsencode(path.name)) <= 200 else hashlib.sha256(os.fsencode(path.name)).hexdigest()
    return path.with_name(f".corsia-live-{name}.stage")


def write_atomic_plain(path: Path, text: str, prior_sha256: str | None = None) -> None:
    """Replace a document's text whole, with no application-DB transaction: a failure leaves the file as it was.

    Validation and registration stay with the document save owner. The stage
    name is deterministic so recovery can remove it after a killed process.
    With ``prior_sha256``, the file is compared with it immediately before the
    rename, in this same synchronous call. A writer can still race the check and rename.
    Without it, a missing file is created with the umask's default permissions.
    """
    from tools.filesystem_effects import stage_bound_bytes, unlink_bound_file

    stage = stage_path(path)
    unlink_bound_file(stage, missing_ok=True)
    try:
        from registry.durable_write_preconditions import checked_file_mode, replace_if_expected

        try:
            mode = checked_file_mode(path, prior_sha256)
        except FileNotFoundError:
            if prior_sha256 is not None:
                raise
            mode = None
        stage_bound_bytes(path, text.encode("utf-8"), leaf=stage.name, mode=mode)
        replace_if_expected(stage, path, prior_sha256)
    finally:
        unlink_bound_file(stage, missing_ok=True)


def write_plain(path: Path, text: str, *, create: bool) -> None:
    """Blocking. Write a plain save's bytes. A failed replacement is refused, and the file is as it was.

    Two kinds of file can't be replaced and are written in place, where a failure can cut them short and
    is raised as it is: one with several hard links, and one whose folder permits no new file or rename.
    """
    from tools.filesystem_effects import bound_parent

    fd = -1
    try:
        try:
            with bound_parent(path, create_parents=create) as parent, contextlib.suppress(FileNotFoundError):
                # A rename would replace a read-only file, so ask for write access to the file itself first.
                fd = parent.open_file(os.O_WRONLY)
            in_place = fd >= 0 and os.fstat(fd).st_nlink > 1
            if not in_place:
                write_atomic_plain(path, text)
        except OSError as exc:
            # Only the system's own refusal has an errno; an unsafe path's FilesystemBindingError has none.
            in_place = fd >= 0 and exc.errno in (errno.EACCES, errno.EPERM)
            if not in_place:
                _log.warning("document write failed: %s", exc.strerror or type(exc).__name__)
                message = CREATE_FAILED_MESSAGE if create else WRITE_FAILED_MESSAGE
                raise DocumentSaveError("save_failed", message) from exc
        if in_place:
            with open(fd, "wb", closefd=False) as file:
                file.truncate()
                file.write(text.encode("utf-8"))
    finally:
        if fd >= 0:
            os.close(fd)
