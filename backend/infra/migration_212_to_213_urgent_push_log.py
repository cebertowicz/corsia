"""Schema 212 -> 213: the urgent push send log, added in place.

The DDL is copied so this migration always creates its original shape. The migration runner owns the transaction.
"""

import sqlite3


def migrate_212_to_213(conn: sqlite3.Connection) -> None:
    """Add the send log table and its time index."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS urgent_push_log (
            id INTEGER PRIMARY KEY,
            created_at TEXT NOT NULL,
            outcome TEXT NOT NULL CHECK(outcome IN ('sent', 'held', 'no_device', 'failed', 'refused', 'declined')),
            caller_thread_id TEXT,
            item_id TEXT,
            title TEXT,
            reason TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_urgent_push_log_created ON urgent_push_log(created_at)")
