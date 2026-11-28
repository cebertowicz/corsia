"""Schema for the urgent push send log (R3, R16): one row per result of an `urgent_push` call.

Append-only, like ``connected_account_audit``: no code deletes or rewrites a row, and nothing prunes. The row never
holds an endpoint, a key, a push-service answer or the pushed line.
"""

#: The six results of an `urgent_push` call (R10).
URGENT_PUSH_OUTCOMES = ("sent", "held", "no_device", "failed", "refused", "declined")

URGENT_PUSH_LOG_SCHEMA_SQL = f"""
    CREATE TABLE IF NOT EXISTS urgent_push_log (
        id INTEGER PRIMARY KEY,
        created_at TEXT NOT NULL,
        outcome TEXT NOT NULL CHECK(outcome IN ({", ".join(repr(o) for o in URGENT_PUSH_OUTCOMES)})),
        caller_thread_id TEXT,
        item_id TEXT,
        title TEXT,
        reason TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_urgent_push_log_created ON urgent_push_log(created_at);
"""
