"""Schema 237 -> 238: each comment counts the times someone moved it to other words.

Every stored comment starts at 0, which is also what a save recorded by an older build reads as, so
nothing already stored counts as moved. Adding the column rewrites no row.

Runs inside the runner's transaction; it never commits or rolls back.
"""

from __future__ import annotations

import sqlite3


def migrate_237_to_238(conn: sqlite3.Connection) -> None:
    columns = {column[1] for column in conn.execute("PRAGMA table_info(doc_comments)")}
    # Without the table yet, it is created on demand from infra/doc_comments_schema.py, column included.
    if columns and "anchor_moves" not in columns:
        conn.execute("ALTER TABLE doc_comments ADD COLUMN anchor_moves INTEGER NOT NULL DEFAULT 0")
