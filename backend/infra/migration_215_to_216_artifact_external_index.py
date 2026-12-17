"""Schema 215 -> 216: index artifact external IDs for identity lookups.

Adds an index only, inside the runner's transaction; repeated runs are safe.
"""
from __future__ import annotations

import sqlite3

from infra.artifact_identity_schema import EXTERNAL_ID_INDEX_SQL


def migrate_215_to_216(conn: sqlite3.Connection) -> None:
    """Index external IDs if the identity table exists."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='artifact_identities'").fetchone():
        conn.execute(EXTERNAL_ID_INDEX_SQL.strip().rstrip(';'))
