"""Schema 217 -> 218: the receipts for standards files delivered at a workflow step start, initially empty."""
import sqlite3

STEP_STANDARDS_RECEIPTS_SQL = """
    CREATE TABLE IF NOT EXISTS step_standards_receipts (
        id TEXT PRIMARY KEY,
        node_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        turn_id TEXT,
        scope_kind TEXT NOT NULL CHECK (scope_kind IN ('workspace', 'project', 'agent')),
        scope_id TEXT NOT NULL,
        path TEXT NOT NULL,
        sha256 TEXT,
        bytes INTEGER,
        created_at TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('delivered', 'named')),
        error TEXT
    )
"""

STEP_STANDARDS_RECEIPTS_PATH_INDEX_SQL = """
    CREATE INDEX IF NOT EXISTS idx_step_standards_receipts_path
        ON step_standards_receipts(path, sha256)
"""

STEP_STANDARDS_RECEIPTS_NODE_INDEX_SQL = """
    CREATE INDEX IF NOT EXISTS idx_step_standards_receipts_node
        ON step_standards_receipts(node_id)
"""


def migrate_217_to_218(conn: sqlite3.Connection) -> None:
    conn.execute(STEP_STANDARDS_RECEIPTS_SQL)
    conn.execute(STEP_STANDARDS_RECEIPTS_PATH_INDEX_SQL)
    conn.execute(STEP_STANDARDS_RECEIPTS_NODE_INDEX_SQL)
