"""What the nightly file cleanup stores and reports: its settings row, its results, its failure categories.

``STATE_KEY`` is one small settings row; ``activated_at`` in it is what allows a
removal at all. The rollout date lives in ``file_cleanup_rollout`` (FK9). Every
failure the cleanup logs is a category from here, never an error's own text,
which can carry a path or a file's name.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import errno
import json
from pathlib import Path
import sqlite3
from traceback import extract_tb
from typing import NamedTuple

from infra.database import write_transaction
from registry.keep_walk import EntryFacts

STATE_KEY = "file_cleanup"
#: Each local day's cleanup has one row in ``fact_extraction_runs``, under this and its date.
NIGHT_PREFIX = "file-cleanup:"

#: FK6: approved design, project owner's decision 2026-12-01.
LEAVING_WINDOW = timedelta(days=2)

NOT_ACTIVATED = "the cleanup is not activated"
INVENTORY = "the work-area inventory failed"


class Due(NamedTuple):
    """An entry whose date has passed: what the night's walk found, and that date."""

    facts: EntryFacts
    leaves: datetime


class Listed(NamedTuple):
    """An entry of an agent's folder that is to leave, for its agent's warning."""

    path: Path
    leaves: datetime  # its own date, the same to the instant on every night until it changes or is kept
    repository: bool  # it holds a Git repository
    told: datetime  # the date the warning gives


@dataclass
class CleanupReport:
    """What one run, or one settling of held entries, found and did. Every path is an entry's own.

    ``unread`` is what nobody could check: an entry, or a whole work area, whose
    entries are then neither still there nor cleared as far as this report knows.
    ``refused`` is what was due and could not be removed; it is where it was.
    """

    stopped: str | None = None  # the category that ended the run before it judged anything
    entries: int = 0
    walked: int = 0
    removed: list[Path] = field(default_factory=list)
    finished: list[Path] = field(default_factory=list)  # recorded by an earlier run, bytes deleted now
    put_back: list[Path] = field(default_factory=list)  # moved aside, then returned to its place
    kept: list[Path] = field(default_factory=list)  # due when judged, not when checked again; never moved
    # Moved aside and not put back, with no record that it left, or nobody can tell: still wanted. Its path there.
    held: list[Path] = field(default_factory=list)
    # Recorded as left, its bytes not deleted yet. Its old path, or the one there once something new has that name.
    undeleted: list[Path] = field(default_factory=list)
    lookalikes: list[Path] = field(default_factory=list)  # named like a holding folder and not one
    unread: list[Path] = field(default_factory=list)
    refused: list[Path] = field(default_factory=list)
    # By the agent whose folder it is, what leaves within ``LEAVING_WINDOW``.
    leaving: dict[str, list[Listed]] = field(default_factory=dict)
    script_held: int = 0  # due by age, and staying only because a registered script's folder holds it
    record_passes: int = 0  # the most readings of the registry one removal's record took


def night_key(day: date) -> str:
    return f"{NIGHT_PREFIX}{day.isoformat()}"


def failure_category(error: BaseException) -> str:
    """What went wrong: a file system error's code name, or another error's type and code line. Never its text."""
    if isinstance(error, sqlite3.Error):
        return "a database error"
    if isinstance(error, OSError):
        name = errno.errorcode.get(error.errno) if isinstance(error.errno, int) else None
        return f"a file system error ({name})" if name else "a file system error"
    frames = extract_tb(error.__traceback__)
    where = f" at {Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else ""
    return f"an unexpected error ({type(error).__name__}{where})"


def parse_instant(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def load_state(connection) -> dict:
    """The cleanup's own settings row; empty when it was never written."""
    row = connection.execute("SELECT value FROM settings WHERE key=?", (STATE_KEY,)).fetchone()
    return json.loads(row[0]) if row else {}


def save_state(connection, state: dict) -> None:
    connection.execute(
        "INSERT INTO settings(key,value,updated_at) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE "
        "SET value=excluded.value, updated_at=excluded.updated_at",
        (STATE_KEY, json.dumps(state, sort_keys=True), datetime.now(timezone.utc).isoformat()))


def is_activated(db) -> bool:
    """Whether the cleanup may remove anything; a row that cannot be read is a no."""
    try:
        return bool(load_state(db).get("activated_at"))
    except (ValueError, AttributeError):
        return False


def activate(db, now: datetime | None = None) -> str:
    """Stamp the rollout date once, when this cleanup first runs on an install.

    FK9 counts the first wait from when the cleanup starts removing under these rules,
    not from when the Keep tables were created. The stamp and the record that it
    was made share one transaction, so a crash leaves both or neither, and the
    stamp only ever moves later. Return the rollout date in force.
    """
    now = now or datetime.now(timezone.utc)
    with write_transaction(db, scope="file_cleanup_activate") as connection:
        state = load_state(connection)
        current = connection.execute(
            "SELECT rolled_out_at FROM file_cleanup_rollout WHERE singleton=1").fetchone()
        if state.get("activated_at") and current is not None:
            return str(current[0])
        stamp = now.astimezone(timezone.utc).isoformat()
        if current is not None and parse_instant(str(current[0])) > now:
            stamp = str(current[0])
        connection.execute(
            "INSERT INTO file_cleanup_rollout(singleton, rolled_out_at) VALUES (1, ?) "
            "ON CONFLICT(singleton) DO UPDATE SET rolled_out_at=excluded.rolled_out_at", (stamp,))
        state["activated_at"] = now.astimezone(timezone.utc).isoformat()
        save_state(connection, state)
        return stamp
