"""Schema 231 -> 232: one triage fact and one outcome per correction and point.

A correction can make several points, each with its own triage and outcome. The two unique indexes
from step 147 allow one of each per correction, so they go. ``outcome_events.dedupe_key`` is already
unique and carries the point: point 1 keeps the key every older fact has, ``<event>:<subject>``, and
a later point adds ``:point:<n>``. An index on (subject, point) could not replace them: a withdrawn
fact loses its attributes, so a withdrawn point 2 would read as point 1.

The journal gains one partial index over its correction notes, so which corrections an agent was
asked to sort is read without scanning the journal. ``json_valid`` guards both expressions: a
malformed row fails neither this step nor a later insert.

No row is written, and every older fact stays valid as point 1. Going back needs the facts of later
points deleted first (every row of the two events whose key is not ``<event>:<subject>``), or the old
unique indexes cannot be built; ``tests/test_migration_231_to_232_correction_points.py`` runs it.

Runs inside the runner's transaction; it never commits or rolls back.
"""

from __future__ import annotations

import sqlite3

#: Frozen here as literal text, with the declaration's own layout: the step must not follow a later
#: change to ``infra.context_change_schema``.
CREATE_NOTE_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_context_changes_correction_note\n"
    "        ON context_change_journal(CASE WHEN json_valid(details_json) "
    "THEN json_extract(details_json,'$.correction_subject') END, created_at)\n"
    "        WHERE CASE WHEN json_valid(details_json) "
    "THEN json_extract(details_json,'$.kind') END='correction_note'"
)


def migrate_231_to_232(conn: sqlite3.Connection) -> None:
    conn.execute("DROP INDEX IF EXISTS idx_learning_loop_triage_subject")
    conn.execute("DROP INDEX IF EXISTS idx_learning_loop_outcome_subject")
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "context_change_journal" not in tables:
        return
    conn.execute(CREATE_NOTE_INDEX)
