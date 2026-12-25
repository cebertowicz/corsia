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
from dataclasses import dataclass
from pathlib import Path

from core.token_estimation import _estimate_tokens
from core.tool_result_projection import HARNESS_TOOL_RESULT_BUDGET_TOKENS

#: The folders draft documents live in: the ``reviewed_drafts`` prefix of each kind.
DRAFT_FOLDERS = frozenset({"email-drafts", "calendar-invites", "message-drafts"})

#: The longest result the model gets uncut, less room for the notes the platform puts around it. A longer one
#: reaches the model with its middle left out. ``read_file``'s own two cuts both start above this.
_UNCUT_TOKENS = HARNESS_TOOL_RESULT_BUDGET_TOKENS - 256


@dataclass(slots=True)
class _Read:
    """The version being read, and the lines of it the agent has not been shown."""

    revision: str
    unseen: set[int]


#: (thread id, resolved file path) -> what the agent was served of the file.
_reads: dict[tuple[str, str], _Read] = {}


def record_read(
    thread_id: str | None, path: Path, data: bytes | None, shown: str, *, offset: int | None = None, limit: int | None = None,
) -> None:
    """Remember what an agent was shown of a draft file; every other read returns at once.

    ``shown`` is the result as the agent gets it. Lines count once they came back uncut, so a long draft is read
    in parts, and only parts of one version add up: the person's change may be in the lines still unseen.
    """
    if not thread_id or data is None or path.parent.name not in DRAFT_FOLDERS:
        return
    if _estimate_tokens(shown) > _UNCUT_TOKENS:
        return
    revision, total = hashlib.sha256(data).hexdigest(), len(data.decode("utf-8").splitlines())
    key = (str(thread_id), str(path.resolve()))
    read = _reads.get(key)
    if read is None or read.revision != revision:
        read = _reads[key] = _Read(revision, set(range(total)))
    first = max(0, (offset or 1) - 1)
    read.unseen.difference_update(range(first, min(total, first + limit) if limit else total))


def revision_of(thread_id: str | None, path: Path) -> str | None:
    """The version of ``path`` the agent has read all of in this process, or None."""
    read = _reads.get((str(thread_id), str(path.resolve()))) if thread_id else None
    return read.revision if read and not read.unseen else None


def how_to_read(path: str, data: bytes) -> str:
    """The words that send an agent to a draft's file, by whether one read can show all of it."""
    lines = data.decode("utf-8", "replace").splitlines()
    if _estimate_tokens("\n".join(f"{number:>6}\t{line}" for number, line in enumerate(lines, 1))) <= _UNCUT_TOKENS:
        return f"Read it with read_file ({path})"
    return (f"It is too long for one read: read all of it with read_file ({path}), using offset and limit, "
            "in parts small enough to come back uncut")


def clear(thread_id: str | None, path: Path) -> None:
    """Forget what the agent read of ``path``; a successful save has just served its bytes."""
    if not thread_id:
        return
    _reads.pop((str(thread_id), str(path.resolve())), None)


def clear_all() -> None:
    """Empty the memory as a restart leaves it."""
    _reads.clear()
