"""Schema 236 -> 237: a table for where a comment sits once people typed over its words.

Creates ``doc_comment_typed_places`` and its index, both empty, and reads nothing.
A comment whose words were typed over before this step keeps its row as it is.

Both statements are idempotent. The SQL is frozen literal text; a later change
to the live schema must not move this step.
"""

from __future__ import annotations

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS doc_comment_typed_places (
    comment_id TEXT PRIMARY KEY REFERENCES doc_comments(id) ON DELETE CASCADE,
    snapshot_id INTEGER NOT NULL REFERENCES doc_comment_snapshots(id),
    from_off INTEGER NOT NULL,
    to_off INTEGER NOT NULL,
    anchor_text TEXT NOT NULL,
    anchor_prefix TEXT,
    anchor_suffix TEXT
)
"""
CREATE_INDEX = "CREATE INDEX IF NOT EXISTS idx_doc_comment_typed_places_snapshot ON doc_comment_typed_places(snapshot_id)"


def migrate_236_to_237(conn) -> None:
    conn.execute(CREATE_TABLE)
    conn.execute(CREATE_INDEX)
