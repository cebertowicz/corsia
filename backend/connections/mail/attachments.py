"""Working-root attachment validation for reviewed email drafts.

Call these synchronous helpers off the event loop.
"""
from __future__ import annotations

import hashlib
import mimetypes
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from connections.mail.email_document import DraftRefused
from tools.filesystem_gate import resolve_path
from tools.reviewed_drafts import working_root

OVERSIZE = "the attachments are too large for this account. Send fewer or smaller files, or share a link instead."


def inspect(thread_id: str, paths: Any, limit: int | None) -> list[dict[str, Any]]:
    if paths is None:
        return []
    if not isinstance(paths, list) or not all(isinstance(item, str) and item.strip() for item in paths):
        raise DraftRefused("Attachments must be a list of workspace file paths.")
    root = working_root(thread_id).resolve()
    where = (
        f"Attachments must be files in {root}, where relative paths also start. "
        "Copy a file from anywhere else there and attach the copy."
    )
    files: list[tuple[Path, int]] = []
    total = 0
    for value in paths:
        try:
            try:
                path = resolve_path(value, root, thread_id=thread_id)
            except PermissionError as exc:
                raise DraftRefused(str(exc)) from None
            if not path.is_relative_to(root):
                raise DraftRefused(f"Attachment {Path(value).name} is outside the folder attachments come from. {where}")
            if not path.is_file():
                raise DraftRefused(f"Attachment {Path(value).name}: there is no file at {path}. {where}")
            size = path.stat().st_size
        except (OSError, ValueError):
            raise DraftRefused(f"Attachment {Path(value).name} is missing or unreadable in the workspace.") from None
        total += size
        if limit is not None and total > limit:
            raise DraftRefused(f"Not sent: {OVERSIZE}")
        files.append((path, size))
    entries: list[dict[str, Any]] = []
    for path, size in files:
        try:
            with path.open("rb") as source:
                data = source.read(size + 1)
        except OSError:
            raise DraftRefused(f"Attachment {path.name} is missing or unreadable in the workspace.") from None
        if len(data) != size:
            raise DraftRefused(f"Attachment {path.name} changed. Save the draft again and show the person.")
        entries.append({"path": str(path.relative_to(root)), "name": path.name, "size": size,
                        "sha256": hashlib.sha256(data).hexdigest()})
    return entries


def keep(thread_id: str, entries: list[dict[str, Any]], limit: int | None) -> list[dict[str, Any]]:
    """The files a draft already carries, for a save that does not name any.

    Refused when one is no longer the file that was saved: recording its new
    contents here would put them in the email with nobody told.
    """
    kept = inspect(thread_id, [entry.get("path") for entry in entries], limit)
    for saved, now in zip(entries, kept, strict=True):
        if now["sha256"] != saved.get("sha256"):
            raise DraftRefused(
                f"Draft not saved: attachment {now['name']} changed since the draft was last saved. To attach it "
                "as it is now, save again with every file you want in attachments, and show the person."
            )
    return kept


def add(thread_id: str, message: EmailMessage, entries: list[dict[str, Any]]) -> None:
    root = working_root(thread_id).resolve()
    for entry in entries:
        try:
            try:
                path = resolve_path(str(entry["path"]), root, thread_id=thread_id)
            except PermissionError as exc:
                raise DraftRefused(str(exc)) from None
            size = entry["size"]
            if not path.is_relative_to(root) or not isinstance(size, int) or size < 0 or not path.is_file():
                raise OSError
            if path.stat().st_size != size:
                raise DraftRefused(f"Attachment {path.name} changed. Save the draft again and show the person.")
            with path.open("rb") as source:
                data = source.read(size + 1)
        except (OSError, ValueError, KeyError, TypeError):
            raise DraftRefused("An attachment is missing or unreadable. Save the draft again.") from None
        if len(data) != size or hashlib.sha256(data).hexdigest() != entry.get("sha256"):
            raise DraftRefused(f"Attachment {path.name} changed. Save the draft again and show the person.")
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        maintype, subtype = mime.split("/", 1)
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=path.name)
