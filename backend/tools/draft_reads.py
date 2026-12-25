"""Which draft files an agent has read in this process, per thread.

A draft save is refused when the document holds a version the agent never read
(``tools.reviewed_drafts._save_draft``). The version read is remembered here at the
point ``tools.filesystem_rw`` serves it, and only for files in the draft folders, so
every other read costs nothing and nothing grows without end. A successful save clears
its entry. After a restart the memory is empty and a save compares with the draft's
recorded revision, so at worst the agent is refused once and reads again; that is
intended, and no column or migration carries this.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

#: The folders draft documents live in: the ``reviewed_drafts`` prefix of each kind.
DRAFT_FOLDERS = frozenset({"email-drafts", "calendar-invites", "message-drafts"})

#: (thread id, resolved file path) -> sha256 of the bytes the agent was served.
_read_revisions: dict[tuple[str, str], str] = {}


def record_read(
    thread_id: str | None, path: Path, data: bytes | None, *, offset: int | None = None, limit: int | None = None,
) -> None:
    """Remember the bytes an agent read of a draft file; every other read returns at once.

    A read of some of its lines is not a read of the draft: the person's change may be in the others.
    """
    if not thread_id or data is None or path.parent.name not in DRAFT_FOLDERS:
        return
    if offset not in (None, 0, 1) or (limit and limit < len(data.splitlines())):
        return
    _read_revisions[(str(thread_id), str(path.resolve()))] = hashlib.sha256(data).hexdigest()


def revision_of(thread_id: str | None, path: Path) -> str | None:
    """The version the agent last read of ``path`` in this process, or None."""
    if not thread_id:
        return None
    return _read_revisions.get((str(thread_id), str(path.resolve())))


def clear(thread_id: str | None, path: Path) -> None:
    """Forget what the agent read of ``path``; a successful save has just served its bytes."""
    if not thread_id:
        return
    _read_revisions.pop((str(thread_id), str(path.resolve())), None)


def clear_all() -> None:
    """Empty the memory as a restart leaves it."""
    _read_revisions.clear()
