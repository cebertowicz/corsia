"""Holding folders: where the file cleanup keeps an entry between taking it and recording that it left.

The cleanup moves an entry into a hidden folder beside it before it writes the
Deleted record, and deletes the bytes only after. The folder's name carries the
removal's own instant, which the record stores as ``removed_at``, so a held entry
and its record are matched by path and instant. Until the record exists the file
has not left: whatever treats a missing file as gone asks ``is_held`` first.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import re

HOLDING_PREFIX = ".corsia-removing-"
_FORM = HOLDING_PREFIX + "%Y%m%dT%H%M%S%fZ"
_NAME = re.compile(re.escape(HOLDING_PREFIX) + r"[0-9]{8}T[0-9]{12}Z")


def holding_name(at: datetime) -> str:
    """The holding folder's name for a removal at ``at``, exact to the microsecond."""
    return at.astimezone(timezone.utc).strftime(_FORM)


def holding_instant(name: str) -> datetime | None:
    """The removal instant a holding folder's name carries; None for any other name."""
    if _NAME.fullmatch(name) is None:
        return None
    try:
        return datetime.strptime(name, _FORM).replace(tzinfo=timezone.utc)
    except ValueError:  # Digits that are no date.
        return None


def has_holding_prefix(name: str) -> bool:
    """Whether a name is set apart for holding folders, a well-formed one or not."""
    return name.startswith(HOLDING_PREFIX)


def _may_be_work_area(folder: Path) -> bool:
    """Whether a folder is laid out like a work area: a ``working`` folder or an agent's own."""
    return folder.name.casefold() == "working" or folder.parent.name.casefold() == ".threads"


def is_held(path: str | Path) -> bool:
    """Whether the entry holding a missing ``path`` sits in a holding folder beside its old place.

    Only for a path already found missing: it lists the work areas above it. Raises
    ``OSError`` when one cannot be read, which is never a no.
    """
    real = Path(path).expanduser().resolve(strict=False)
    for area in real.parents:
        if not _may_be_work_area(area):
            continue
        entry = real.parts[len(area.parts)]
        try:
            with os.scandir(area) as listing:
                holding = [item.name for item in listing if holding_instant(item.name) is not None]
        except (FileNotFoundError, NotADirectoryError):
            continue
        for name in holding:
            try:
                os.lstat(area / name / entry)
            except (FileNotFoundError, NotADirectoryError):
                continue
            return True
    return False


def surely_gone(path: str | Path) -> bool:
    """Whether a file just found missing has really left; a disk that cannot say is a no.

    The look at the path after the listing covers an entry put back between the
    caller's own look and the listing.
    """
    try:
        if is_held(path):
            return False
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False
