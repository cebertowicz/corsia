"""Schema 236 -> 237: index the lessons waiting to be saved.

``infra.placement_marks`` counts them, and ``continuity_edit`` asks while it holds the write lock.
No index covered the question, so each count read every saved entry and its text, and every other
save waited for it.

Adds the index only; no row changes, and a second run does nothing. Building it reads the table
once. Runs inside the runner's transaction; it never commits or rolls back.
"""

from __future__ import annotations

import sqlite3

#: The statement ``infra.continuity_schema`` declares, frozen here as literal text rather than
#: imported: a step must keep writing what it wrote the day it landed. The layout is the
#: declaration's own, because SQLite stores the text after the name as written.
CREATE_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_continuity_entries_selected\n"
    "        ON continuity_entries(thread_id, history_epoch, revision, placement_revision)\n"
    "        WHERE state='active' AND placement_state='selected'"
)


def migrate_236_to_237(db: sqlite3.Connection) -> None:
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "continuity_entries" in tables:
        db.execute(CREATE_INDEX)
