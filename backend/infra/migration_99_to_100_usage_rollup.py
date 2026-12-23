"""Schema 99 -> 100: add the hourly ``llm_usage`` rollup tables and the created_at index.

Purely additive: three empty tables and two indexes, no row or column changes.
The created_at index reads ``llm_usage`` once (about 0.3s for half a million
rows). The rollup itself is built lazily by the first Measurement read, never
here.

Runs inside the runner's transaction; it never commits or rolls back.
"""

from __future__ import annotations

import sqlite3

# Frozen at this migration; later schema changes must not alter it.
USAGE_ROLLUP_TABLES: dict[str, str] = {
    "llm_usage_hourly": """
    CREATE TABLE IF NOT EXISTS llm_usage_hourly (
        hour TEXT NOT NULL, thread_id TEXT, model TEXT, source TEXT,
        context_manifest_id TEXT, vendor_account_id TEXT,
        admission TEXT NOT NULL, input_tier TEXT NOT NULL, idle_hours INTEGER NOT NULL,
        records INTEGER NOT NULL, prompt_tokens INTEGER, completion_tokens INTEGER,
        cache_creation_tokens INTEGER, cache_read_tokens INTEGER, total_tokens INTEGER,
        fresh_tokens INTEGER, fresh_unknown_records INTEGER,
        cost_usd REAL, cost_records INTEGER NOT NULL, first_at TEXT NOT NULL
    )""",
    "idx_llm_usage_hourly_hour": """
    CREATE INDEX IF NOT EXISTS idx_llm_usage_hourly_hour ON llm_usage_hourly(hour, thread_id)""",
    # ``seq`` grows on every re-mark, so a refresh clears only the mark it rebuilt.
    "llm_usage_hourly_dirty": """
    CREATE TABLE IF NOT EXISTS llm_usage_hourly_dirty (
        hour TEXT PRIMARY KEY, seq INTEGER NOT NULL DEFAULT 1
    )""",
    # ``built_through`` is an exclusive hour key; ``definition`` names the
    # grouping that built the rows, so a changed grouping rebuilds lazily.
    "llm_usage_hourly_state": """
    CREATE TABLE IF NOT EXISTS llm_usage_hourly_state (
        id INTEGER PRIMARY KEY CHECK (id = 1), definition TEXT NOT NULL, built_through TEXT NOT NULL
    )""",
    # The rollup's builds and raw tails range over created_at.
    "idx_llm_usage_created_at": """
    CREATE INDEX IF NOT EXISTS idx_llm_usage_created_at ON llm_usage(created_at)""",
}


def migrate_99_to_100(conn: sqlite3.Connection) -> None:
    """Create the rollup storage a fresh schema has; a database without a ledger gets no ledger index."""
    has_ledger = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='llm_usage'").fetchone()
    for name, sql in USAGE_ROLLUP_TABLES.items():
        if has_ledger or name != "idx_llm_usage_created_at":
            conn.execute(sql)
