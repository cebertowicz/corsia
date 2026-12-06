"""Schema 217 -> 218: index the person's commented documents by document.

Adds an index only, inside the runner's transaction; repeated runs are safe.
"""
from __future__ import annotations

import sqlite3

from infra.doc_comments_schema import USER_COMMENTS_BY_ARTIFACT_INDEX_SQL


def migrate_217_to_218(conn: sqlite3.Connection) -> None:
    """Index the person's comments by document if the comment table exists."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='doc_comments'").fetchone():
        conn.execute(USER_COMMENTS_BY_ARTIFACT_INDEX_SQL.strip().rstrip(";"))
