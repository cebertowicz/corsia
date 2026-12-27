"""Schema 238 -> 239: index when each user message came and the turn it belongs to, by its id.

``core.correction_attribution`` looks up every classified message by id for its time, thread and
turn. SQLite stores the time and the turn after the message's text, so each lookup read the whole
message. This index holds everything the lookup needs.

Adds the index only; no row changes, and a second run does nothing. Building it reads ``messages``
once. Runs inside the runner's transaction; it never commits or rolls back.
"""

from __future__ import annotations

import sqlite3

#: The statement ``infra.measurement_schema`` declares, frozen here as literal text rather than
#: imported: a step must keep writing what it wrote the day it landed. The layout is the
#: declaration's own, because SQLite stores the text after the name as written.
CREATE_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_measurement_user_messages\n"
    "        ON messages(id, created_at, thread_id, active_turn_id) WHERE role='user'"
)


def migrate_238_to_239(db: sqlite3.Connection) -> None:
    columns = {row[1] for row in db.execute("PRAGMA table_info(messages)")}
    if {"id", "created_at", "thread_id", "active_turn_id", "role"} <= columns:
        db.execute(CREATE_INDEX)
