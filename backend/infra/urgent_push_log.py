"""The urgent push send log (R3, R16): the one writer and the one reader of ``urgent_push_log``.

Append-only: nothing here updates, deletes or prunes a row. A row holds the result, the calling thread, the Activity item,
the title (none for a decline or a refusal) and the reason after R19's one-line clean-up. It never holds an endpoint, a key,
a push-service answer or the pushed line. A write that fails never changes what the tool returns: the send already happened.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import datetime, timedelta, timezone

from infra.database import get_db, write_transaction
from infra.push_guard import REASON_MAX, TITLE_MAX, PushRefused, clean
from infra.time import utc_now_iso, utc_storage_iso_to_api

log = logging.getLogger(__name__)

#: The six results of an `urgent_push` call (R10); the table's CHECK in `infra.key_store_schema` lists the same six.
URGENT_PUSH_OUTCOMES = ("sent", "held", "no_device", "failed", "refused", "declined")

#: What a log row stores for an item id: an Activity item id (the same shape a tap path takes).
_ITEM_ID = re.compile(r"[A-Za-z0-9._~-]{1,100}")
#: The health check reads the last day's rows.
READ_WINDOW = timedelta(days=1)


def _text(value: object, limit: int) -> str | None:
    try:
        return clean(value, limit, "text")
    except PushRefused:
        return None


def append(entry: dict, *, db: sqlite3.Connection | None = None) -> bool:
    """Add one row for an `urgent_push` result; False when the entry is not a row or the write failed (never raises)."""
    outcome = entry.get("outcome")
    if outcome not in URGENT_PUSH_OUTCOMES:
        return False
    caller, item = entry.get("caller"), entry.get("item_id")
    refused_or_declined = outcome in ("refused", "declined")
    try:
        with write_transaction(db, scope="urgent_push_log_append") as conn:
            conn.execute(
                "INSERT INTO urgent_push_log (created_at, outcome, caller_thread_id, item_id, title, reason) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    utc_now_iso(),
                    outcome,
                    caller if isinstance(caller, str) and 0 < len(caller) <= 100 else None,
                    item if isinstance(item, str) and _ITEM_ID.fullmatch(item) else None,
                    None if refused_or_declined else _text(entry.get("title"), TITLE_MAX),
                    None if outcome == "refused" else _text(entry.get("reason"), REASON_MAX),
                ),
            )
        return True
    except Exception:  # noqa: BLE001 - the row is a record, not part of the answer; say that it failed, never what it held
        log.warning("urgent push log write failed")
        return False


def recent(*, now: datetime | None = None, db: sqlite3.Connection | None = None) -> list[dict]:
    """The last day's rows, oldest first, for the CORSIA agent's daily health check."""
    since = ((now or datetime.now(timezone.utc)) - READ_WINDOW).strftime("%Y-%m-%dT%H:%M:%S")
    conn = db if db is not None else get_db()
    rows = conn.execute(
        "SELECT id, created_at, outcome, caller_thread_id, item_id, title, reason FROM urgent_push_log"
        " WHERE created_at >= ? ORDER BY id",
        (since,),
    ).fetchall()
    return [{**dict(row), "created_at": utc_storage_iso_to_api(row["created_at"])} for row in rows]
