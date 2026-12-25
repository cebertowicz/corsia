"""What the retention sweep's ``working/`` trim may take, besides an entry's own age.

The nightly file cleanup (``core.file_cleanup``) replaces the trim. The trim goes on
until 14 days after that cleanup started on the install, for what was there before the
start, and then ends. What was made since belongs to the cleanup, which warns the
file's agent and records the removal; the trim does neither.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import math
from pathlib import Path
import sqlite3

from loguru import logger

from core.file_cleanup_state import failure_category, load_state, parse_instant

_LAST_DAYS = timedelta(days=14)
_EVERYTHING, _NOTHING = math.inf, -math.inf


def taken_if_there_before(db, now: datetime, report) -> float:
    """The instant an entry must have been in ``working/`` before for the trim to take it.

    A start that can't be read lets the trim take nothing, and counts as its error.
    """
    try:
        started = load_state(db).get("activated_at")
        if not started:
            return _EVERYTHING
        start = parse_instant(started)
        return start.timestamp() if start <= now < start + _LAST_DAYS else _NOTHING
    except (sqlite3.Error, ValueError, AttributeError, TypeError) as error:
        report.working_trim_errors += 1
        logger.warning("working trim removed nothing, the cleanup's start could not be read: {}",
                       failure_category(error))
        return _NOTHING


def was_there_before(unit: Path, instant: float) -> bool:
    """Whether the entry itself was in place before ``instant``.

    Its inode's change time is set when it is made, copied or moved here, whatever
    date it carries, and no program can choose it. A later change to the entry moves it
    too, so a yes is certain and a no only leaves the entry to the cleanup.
    """
    return unit.lstat().st_ctime < instant


def protected_working_dirs(db) -> tuple[set[Path], set[Path]]:
    """Read active and always-protected paths once, with their ancestors.

    A settled worker retains every active identity, including a released
    ephemeral one. Every eligible thread retains durable active identities and
    open-ask targets. The one query keeps the two protection classes in sync.
    """
    from plans.public import open_asks_sql

    open_ask_paths = open_asks_sql(
        "i.path, 0 AS active_identity, 1 AS always_protected",
        joins="JOIN artifact_identities i ON i.id=l.artifact_id",
        by="all",
    ) + " AND i.path IS NOT NULL AND i.path != ''"
    rows = db.execute(
        "SELECT path, 1 AS active_identity, "
        "retention='durable' AS always_protected "
        "FROM artifact_identities "
        "WHERE state='active' AND path IS NOT NULL AND path != '' "
        "UNION " + open_ask_paths
    ).fetchall()
    active_dirs: set[Path] = set()
    always_dirs: set[Path] = set()
    for row in rows:
        if "://" in row["path"]:
            continue
        path = Path(row["path"]).expanduser().resolve(strict=False)
        paths = {path, *path.parents}
        if row["active_identity"]:
            active_dirs.update(paths)
        if row["always_protected"]:
            always_dirs.update(paths)
    return active_dirs, always_dirs
