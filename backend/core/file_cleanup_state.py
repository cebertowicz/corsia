"""What the nightly file cleanup stores and reports: its settings row, its results, its failure categories.

``STATE_KEY`` is one small settings row. A start in it is what allows a removal at all:
``helpers_activated_at`` for finished helpers' files, ``activated_at`` for every work
area's. Each has its own date: the first is in that row, the second is the rollout date
in ``file_cleanup_rollout`` (FK9). Every failure the cleanup logs is a category from
here, never an error's own text, which can carry a path or a file's name.

Approved file keep and cleanup design, project owner's decisions 2026-12-01 and 2026-12-25.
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
#: In that row, when the cleanup started for finished helpers' files.
HELPERS_ACTIVATED = "helpers_activated_at"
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
    repository_held: int = 0  # due by date, and staying because it holds or is part of a Git repository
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


class Starts(NamedTuple):
    """The starts there have been on this install."""

    helpers: datetime | None  # the start for finished helpers' files alone
    everything: bool


def read_starts(db) -> Starts:
    """The starts as the settings row has them now; none when it cannot be read."""
    try:
        state = load_state(db)
        helpers = state.get(HELPERS_ACTIVATED)
        return Starts(parse_instant(helpers) if helpers else None, bool(state.get("activated_at")))
    except (ValueError, AttributeError, TypeError):
        return Starts(None, False)


def is_activated(db, *, everything: bool = False) -> bool:
    """Whether the cleanup may remove anything, or with ``everything``, from any work area."""
    starts = read_starts(db)
    return starts.everything or (starts.helpers is not None and not everything)


def first_start(state: dict) -> str | None:
    """When the cleanup first started on this install, in whichever way."""
    return state.get(HELPERS_ACTIVATED) or state.get("activated_at")


def activate(db, now: datetime | None = None, *, everything: bool = False) -> str:
    """Record a start once, and return the date its first wait counts from.

    The start for finished helpers' files writes only its own date, which a later start
    for everything leaves as it is.
    """
    now = now or datetime.now(timezone.utc)
    if everything:
        return _activate_everything(db, now)
    with write_transaction(db, scope="file_cleanup_activate") as connection:
        state = load_state(connection)
        if state.get(HELPERS_ACTIVATED) is None:
            state[HELPERS_ACTIVATED] = now.astimezone(timezone.utc).isoformat()
            save_state(connection, state)
        return state[HELPERS_ACTIVATED]


def _activate_everything(db, now: datetime) -> str:
    """Stamp the rollout date once, when the cleanup starts for every work area.

    FK9 counts the first wait from when the cleanup starts removing under these rules,
    not from when the Keep tables were created. The stamp and the record that it
    was made share one transaction, so a crash leaves both or neither, and the
    stamp only ever moves later. Return the rollout date in force.
    """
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
