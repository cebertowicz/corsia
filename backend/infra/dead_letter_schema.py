"""Events that reached no agent, one row for each time one was set aside.

``idx_dead_letter_event`` answers "was this event set aside already?", which writers ask while they
hold the write lock (``events.platform``, ``automation.plan_liveness_terminal``). Nothing empties
the table, so without the index each ask reads all of it.
"""

from __future__ import annotations

DEAD_LETTER_SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS dead_letter_events (
        id TEXT PRIMARY KEY,
        internal_event TEXT NOT NULL,
        external_id TEXT,
        reason TEXT NOT NULL,
        payload_json TEXT,
        status TEXT NOT NULL DEFAULT 'parked',
        created_at TEXT NOT NULL, code_named INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS idx_dead_letter_status
        ON dead_letter_events(status, created_at);
    CREATE INDEX IF NOT EXISTS idx_dead_letter_event
        ON dead_letter_events(internal_event, external_id);
"""
