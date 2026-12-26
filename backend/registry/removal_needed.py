"""Was a file the cleanup removed needed after all? The approved design's first measure; its target is none.

Someone who opens a path that is no longer there tells here. If the cleanup removed it, or a
folder above it, one event is recorded for that removal and kind of reader, ever. The look and
the write happen on a thread of their own, so the read being watched is never slowed, changed or
failed: whatever goes wrong here is dropped. A removal is known for as long as its Deleted record
is kept.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import threading
from typing import Literal
import unicodedata

from loguru import logger

from infra import database
from infra.database import write_transaction
from infra.outcome_events import record_outcome_event
from registry.holding import surely_gone

NEEDED = "document.file_cleanup.needed"
#: The cleanup takes entries only from an agent's own folder or a shared ``working`` folder.
_AREAS = frozenset({".threads", "working"})
#: Looks that may wait at once; one more is dropped, so a burst of missing paths costs little.
_WAITING = 32

_room = threading.BoundedSemaphore(_WAITING)
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="removal-needed")


def opened_missing(path: str | Path | None, by: Literal["person", "agent"]) -> None:
    """Note that a reader found nothing at ``path``. Returns at once and never raises.

    None is a path the reader was never let through to, and is not noted.
    """
    if path is None:
        return
    try:
        if _AREAS.isdisjoint(part.casefold() for part in Path(path).parts) or not _room.acquire(blocking=False):
            return
        try:
            _worker.submit(_look, str(path), by, Path(database.DB_PATH), datetime.now(timezone.utc))
        except BaseException:
            _room.release()
            raise
    except Exception as error:
        _dropped(error)


def _look(path: str, by: str, database_path: Path, at: datetime) -> None:
    try:
        missing = Path(path).expanduser().resolve(strict=False)
        if surely_gone(missing):
            # The database in use when the path was opened, and never a new one.
            with closing(sqlite3.connect(f"{database_path.absolute().as_uri()}?mode=rw", uri=True)) as db:
                _record(db, missing, by, at)
    except Exception as error:
        _dropped(error)
    finally:
        _room.release()


def _record(db: sqlite3.Connection, missing: Path, by: str, at: datetime) -> None:
    # Either composition and any case may have been typed. The newest removal is the one the reader ran into.
    names = {unicodedata.normalize(form, str(path)) for path in (missing, *missing.parents) for form in ("NFC", "NFD")}
    row = db.execute(
        f"SELECT id,removed_at FROM file_removals WHERE path COLLATE NOCASE IN ({','.join('?' * len(names))}) "
        "ORDER BY julianday(removed_at) DESC,id DESC LIMIT 1", tuple(names),
    ).fetchone()
    if row is None:
        return
    removal_id, removed_at = row
    # An id can be given again once its record has expired; with the instant it is one removal's own.
    key = f"{NEEDED}:{removal_id}:{removed_at}:{by}"
    if db.execute("SELECT 1 FROM outcome_events WHERE dedupe_key=?", (key,)).fetchone():
        return
    days = (at - datetime.fromisoformat(removed_at)).total_seconds() / 86400
    with write_transaction(db, scope="file_cleanup_needed") as connection:
        record_outcome_event(
            connection, dedupe_key=key, event_name=NEEDED, source="corsia", provenance="instrumented",
            ts=at.isoformat(),
            attributes={"removal_id": str(removal_id), "by": by, "days_since": round(max(days, 0.0), 2)},
        )


def _dropped(error: Exception) -> None:
    logger.debug("a look for a removed file was dropped: {}", type(error).__name__)
