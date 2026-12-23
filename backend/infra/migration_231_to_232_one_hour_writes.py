"""Schema 231 -> 232: add the 1-hour sum and its live-start index.

``llm_usage_hourly`` and ``llm_usage_node_groups`` gain
``cache_creation_1h_tokens INTEGER NOT NULL DEFAULT 0``: the part of
``cache_creation_tokens`` that is a Claude cache write kept 1 hour, priced at
its own rate wherever usage rows are priced. Existing summary rows initially
read 0; the summary refresh fills any recorded 1-hour counts.

The columns and partial index are idempotent. The SQL is frozen literal text;
a later change to the live schema must not move this step.
"""

from __future__ import annotations


def migrate_231_to_232(conn) -> None:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in ("llm_usage_hourly", "llm_usage_node_groups"):
        if table not in tables:
            continue
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if "cache_creation_1h_tokens" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN cache_creation_1h_tokens INTEGER NOT NULL DEFAULT 0")
    if "llm_usage" in tables:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_llm_usage_cache_write_split_start ON llm_usage(created_at) "
                     "WHERE cache_creation_1h_tokens IS NOT NULL")
