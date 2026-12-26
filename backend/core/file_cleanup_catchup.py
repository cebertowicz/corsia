"""Repair message-link Keeps after a stop between the message and its after-commit effect."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from core.file_cleanup_state import load_state, save_state
from doceditor.document_scope import card_roots
from infra.chat_comment_answers import VISIBLE_CONTENT, VISIBLE_CONTENT_JOIN
from infra.database import write_transaction
from infra.message_link_keep import LINK_VISIBILITY_PATH
from registry.keep_store import write_resolved_keep
from registry.path_cards import reference_cards, targets

#: FK4, approved file keep and cleanup design, project owner's decision 2026-12-01: how long a shown link keeps a file.
_KEEP_PERIOD = timedelta(days=90)
#: How many rowids one read covers. While a read lasts, the database's checkpoint cannot pass it.
#: Measured over 1.2 million messages (two runs, cebertowicz/corsia#4948): the longest read took
#: 69 to 100 ms at this size, against 50 to 97 s for one unsplit read. The cost is more reads: the
#: typical wait for another writer rose from 2 to about 9 ms. A larger range trades that back.
_RANGE = 2_000
_WINDOW = "m.role='assistant' AND julianday(m.created_at)>julianday(?)"
_COLUMNS = f"m.id,m.created_at,{VISIBLE_CONTENT} AS text,t.user_id,t.project_id"


def catch_up_message_links(db, now: datetime) -> None:
    """Keep the files of the messages since the cursor, a short range of rowids at a time.

    The cursor moves past a range only once all its marks commit, so a run that
    stops carries on from the last finished range.

    A Focus fallback can promote an older message behind the cursor. The durable
    update state records the promotion even after a replacement removes the visible
    update row. Recheck those promotions for the original message's Keep period,
    after the messages, so one promoted while they were read is found too.
    """
    lower = (now - _KEEP_PERIOD).isoformat()
    while (last := _last_message(db)) and not _read_through(db, lower, last):
        pass
    first = _first_promotable(db, lower, load_state(db).get("message_catchup", {}).get("promotion"))
    through = db.execute("SELECT MAX(rowid) FROM message_update_state").fetchone()[0] or 0
    for start in range(first[0], through + 1, _RANGE):
        _promotions(db, lower, start, min(start + _RANGE - 1, through))
    with write_transaction(db, scope="file_cleanup_message_catchup") as connection:
        state = load_state(connection)
        state["message_catchup"] = {"message": [0, None], **state.get("message_catchup", {}), "promotion": first}
        save_state(connection, state)


def _last_message(db) -> tuple[int, str] | None:
    row = db.execute("SELECT rowid,id FROM messages ORDER BY rowid DESC LIMIT 1").fetchone()
    return (row[0], row[1]) if row else None


def _is_message(db, rowid: int, message_id: str | None) -> bool:
    return db.execute("SELECT 1 FROM messages WHERE rowid=? AND id=?", (rowid, message_id)).fetchone() is not None


def _read_through(db, lower: str, last: tuple[int, str]) -> bool:
    """Read from the cursor through the ``last`` message; False when that one was deleted meanwhile."""
    after, message_id = load_state(db).get("message_catchup", {}).get("message", [0, None])
    # Deleting the last messages can recycle their SQLite rowids. Recheck the
    # bounded Keep period if that happened, rather than pass over a new row.
    if after and not _is_message(db, after, message_id):
        after = 0
    while after < last[0]:
        through = min(after + _RANGE, last[0])
        _new_messages(db, lower, after, through)
        if not _advance(db, through, last):
            return False
        after = through
    return True


def _advance(db, through: int, last: tuple[int, str]) -> bool:
    """Move the cursor to the newest message up to ``through``, all of whose marks are written.

    Not when the ``last`` message is gone. While it exists every new message comes after
    it; without it a new one can take a rowid of a range already read.
    """
    with write_transaction(db, scope="file_cleanup_message_cursor") as connection:
        if not _is_message(connection, *last):
            return False
        row = connection.execute(
            "SELECT rowid,id FROM messages WHERE rowid<=? ORDER BY rowid DESC LIMIT 1", (through,)).fetchone()
        if row is not None:
            state = load_state(connection)
            state["message_catchup"] = {**state.get("message_catchup", {}), "message": [row[0], row[1]]}
            save_state(connection, state)
    return True


def _new_messages(db, lower: str, after: int, through: int) -> None:
    _keep_linked(
        db,
        f"SELECT {_COLUMNS} FROM messages m {VISIBLE_CONTENT_JOIN} "
        "JOIN threads t ON t.id=m.thread_id "
        f"WHERE m.rowid>? AND m.rowid<=? AND {_WINDOW} "
        "AND COALESCE(CASE WHEN json_valid(m.metadata) THEN json_extract(m.metadata,?) END,1) != 0 "
        "ORDER BY m.rowid",
        (after, through, lower, LINK_VISIBILITY_PATH),
    )


def _first_promotable(db, lower: str, previous: list | None) -> list:
    """The first update row still inside the Keep period. Those before it can never matter again."""
    first, message_id = previous or [0, None]
    if first and not db.execute("SELECT 1 FROM message_update_state WHERE rowid=? AND message_id=?",
                                (first, message_id)).fetchone():
        first, message_id = 0, None  # Deleted since, so its rowid may be another row's now.
    row = db.execute("SELECT rowid,message_id FROM message_update_state WHERE rowid>=? "
                     "AND julianday(posted_at)>julianday(?) ORDER BY rowid LIMIT 1", (first, lower)).fetchone()
    return [row[0], row[1]] if row else [first, message_id]


def _promotions(db, lower: str, first: int, through: int) -> None:
    _keep_linked(
        db,
        f"SELECT {_COLUMNS} FROM message_update_state s "
        f"JOIN messages m ON m.id=s.message_id AND m.thread_id=s.thread_id {VISIBLE_CONTENT_JOIN} "
        "JOIN threads t ON t.id=m.thread_id "
        "WHERE s.rowid>=? AND s.rowid<=? AND s.update_kind='reminder_fallback' "
        f"AND {_WINDOW} ORDER BY s.rowid",
        (first, through, lower),
    )


def _keep_linked(db, sql: str, parameters: tuple) -> None:
    """Keep the files these messages name. The read ends before any text is searched and before the first write."""
    for row in db.execute(sql, parameters).fetchall():
        if targets(row["text"] or ""):
            _keep_message(db, row)


def _keep_message(db, row) -> None:
    origin, bases, fallback = card_roots(row["project_id"], db)
    cards = reference_cards(db, row["text"], bases, row["user_id"], origin=origin, fallback_origin=fallback, strict=True)
    paths = [str(Path(card["path"]).resolve()) for card in cards if _local_available(card)]
    if not paths:
        return
    with write_transaction(db, scope="file_cleanup_message_keeps") as connection:
        for path in paths:
            write_resolved_keep(path, kind="shown", by_id=None, source="message", db=connection, at=row["created_at"])


def _local_available(card: dict) -> bool:
    path = card.get("path")
    return bool(card.get("available") and path and "://" not in path)
