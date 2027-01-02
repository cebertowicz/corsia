"""Schema 241 -> 242: a table for approved document versions.

Creates ``artifact_approvals`` and its indexes, all empty, and reads nothing.
Every statement is idempotent. The SQL is frozen literal text; a later change
to the live schema must not move this step.
"""

from __future__ import annotations

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS artifact_approvals (
    artifact_id TEXT NOT NULL,
    node_id TEXT,
    source TEXT NOT NULL CHECK (source IN ('bar', 'comment', 'message', 'save', 'suggestion')),
    source_id TEXT,
    doc_sha256 TEXT,
    copy_path TEXT,
    not_kept TEXT,
    images TEXT NOT NULL,
    at TEXT NOT NULL
)
"""
CREATE_NODE_INDEX = "CREATE INDEX IF NOT EXISTS idx_artifact_approvals_node ON artifact_approvals(node_id)"
CREATE_COPY_INDEX = "CREATE INDEX IF NOT EXISTS idx_artifact_approvals_copy_path ON artifact_approvals(copy_path)"
CREATE_AT_INDEX = "CREATE INDEX IF NOT EXISTS idx_artifact_approvals_artifact_at ON artifact_approvals(artifact_id, at)"


def migrate_241_to_242(conn) -> None:
    conn.execute(CREATE_TABLE)
    conn.execute(CREATE_NODE_INDEX)
    conn.execute(CREATE_COPY_INDEX)
    conn.execute(CREATE_AT_INDEX)
