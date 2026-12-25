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
_WINDOW = "m.role='assistant' AND julianday(m.created_at)>julianday(?)"
_COLUMNS = f"m.id,m.created_at,{VISIBLE_CONTENT} AS text,t.user_id,t.project_id"


def catch_up_message_links(db, now: datetime) -> None:
    """Advance the message cursor only once all marks through this snapshot commit.

    A Focus fallback can promote an older message behind the cursor. The durable
    update state records the promotion even after a replacement removes the visible
    update row. Recheck those promotions for the original message's Keep period.
    """
    previous = load_state(db).get("message_catchup", {})
    lower = (now - _KEEP_PERIOD).isoformat()
    bounds = db.execute(
        "SELECT (SELECT MAX(rowid) FROM messages), (SELECT MAX(rowid) FROM message_update_state), "
        "(SELECT id FROM messages ORDER BY rowid DESC LIMIT 1)"
    ).fetchone()
    after, previous_id = previous.get("message", [0, None])
    # Deleting the last messages can recycle their SQLite rowids. Recheck the
    # bounded Keep period if that happened, rather than pass over a new row.
    if after and not db.execute("SELECT 1 FROM messages WHERE rowid=? AND id=?", (after, previous_id)).fetchone():
        after = 0
    through = bounds[0] or 0
    _new_messages(db, lower, after, through)
    first = _first_promotable(db, lower, previous.get("promotion"))
    _promotions(db, lower, after, first[0], bounds[1] or 0)
    with write_transaction(db, scope="file_cleanup_message_catchup") as connection:
        state = load_state(connection)
        state["message_catchup"] = {"message": [through, bounds[2]], "promotion": first}
        save_state(connection, state)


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


def _promotions(db, lower: str, last_message: int, first: int, through: int) -> None:
    _keep_linked(
        db,
        f"SELECT {_COLUMNS} FROM message_update_state s "
        f"JOIN messages m ON m.id=s.message_id AND m.thread_id=s.thread_id {VISIBLE_CONTENT_JOIN} "
        "JOIN threads t ON t.id=m.thread_id "
        "WHERE s.rowid>=? AND s.rowid<=? AND s.update_kind='reminder_fallback' "
        f"AND m.rowid<=? AND {_WINDOW} ORDER BY s.rowid",
        (first, through, last_message, lower),
    )


def _keep_linked(db, sql: str, parameters: tuple) -> None:
    """Keep the files these messages name. The read ends before the first write, holding only messages that name one."""
    for row in [row for row in db.execute(sql, parameters) if targets(row["text"] or "")]:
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
