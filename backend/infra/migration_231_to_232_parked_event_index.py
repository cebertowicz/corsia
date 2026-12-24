"""Schema 231 -> 232: index set-aside events by the event they came from.

An event that reaches no agent is set aside in ``dead_letter_events``. Before setting one aside,
``events.platform`` asks whether that same event is there already (``_parked``), and it asks while
it holds the write lock. No index covered the question, so each new event of this kind read the
whole table, which nothing ever empties, and every other save waited for it.

Adds the index only; no row changes, and a second run does nothing. Building it reads the table
once. Runs inside the runner's transaction; it never commits or rolls back.
"""

from __future__ import annotations

import sqlite3

#: The statement ``infra.dead_letter_schema`` declares, frozen here as literal text rather than imported: a step
#: must keep writing what it wrote the day it landed. The layout is the declaration's own, because
#: SQLite stores the text after the name as written.
CREATE_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_dead_letter_event\n"
    "        ON dead_letter_events(internal_event, external_id)"
)


def migrate_231_to_232(db: sqlite3.Connection) -> None:
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "dead_letter_events" in tables:
        db.execute(CREATE_INDEX)
