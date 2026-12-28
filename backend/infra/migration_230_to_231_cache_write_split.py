"""Schema 230 -> 231: Claude's 5-minute and 1-hour prompt-cache writes.

``llm_usage`` gains two nullable columns beside ``cache_creation_tokens``:
the split Claude's usage block reports in ``cache_creation``, or NULL when
the vendor reported none. ``cache_creation_tokens`` keeps its value and
meaning; nothing reads the new columns yet.

``ADD COLUMN`` only: no default, so existing rows read NULL and SQLite does
not rewrite the table. Idempotent per column, so a re-run after a partial
apply is safe. The SQL is frozen literal text; a later change to the live
schema must not move this step.
"""

from __future__ import annotations


def migrate_230_to_231(db) -> None:
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "llm_usage" not in tables:
        return
    columns = {row[1] for row in db.execute("PRAGMA table_info(llm_usage)")}
    if "cache_creation_5m_tokens" not in columns:
        db.execute("ALTER TABLE llm_usage ADD COLUMN cache_creation_5m_tokens INTEGER")
    if "cache_creation_1h_tokens" not in columns:
        db.execute("ALTER TABLE llm_usage ADD COLUMN cache_creation_1h_tokens INTEGER")
