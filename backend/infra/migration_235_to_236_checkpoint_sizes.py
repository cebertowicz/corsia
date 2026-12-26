"""Schema 235 -> 236: a small table for each installed checkpoint's sizes.

Creates ``checkpoint_sizes`` and its index, both empty. Checkpoints installed
before this step get no row and the report does not count them: working their
sizes out would read every stored checkpoint's text.

Both statements are idempotent. The SQL is frozen literal text; a later change
to the live schema must not move this step.
"""

from __future__ import annotations

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS checkpoint_sizes (
    generation_order INTEGER PRIMARY KEY,  -- the checkpoint's own
    thread_id TEXT NOT NULL,
    installed_at TEXT NOT NULL,
    sizes_json TEXT  -- NULL until the save after the install
)
"""
CREATE_INDEX = "CREATE INDEX IF NOT EXISTS checkpoint_sizes_installed ON checkpoint_sizes(installed_at)"


def migrate_235_to_236(conn) -> None:
    conn.execute(CREATE_TABLE)
    conn.execute(CREATE_INDEX)
