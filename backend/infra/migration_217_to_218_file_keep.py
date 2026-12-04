"""Schema 217 -> 218: Keep marks, rollout and cleanup-removal history.

Derived data: rollout.rolled_out_at is the migration time. file_keeps.path is
resolved from the identity path; kept_at comes from comment/ask creation;
kept_by_kind is shown, kept_by_id is NULL, and source identifies comment or
review. For a path with several records, only the latest mark is retained.
file_keep_generation.value counts backfill writes; entry-fact and removal tables
start empty.
"""

import re

from infra.keep_schema import KEEP_SCHEMA_SQL, KEEP_INVALIDATION_TRIGGERS
from registry.keep_store import write_keep


def migrate_217_to_218(db) -> None:
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for statement in KEEP_SCHEMA_SQL.split(";"):
        if statement.strip() and ("ON artifact_identities(" not in statement or "artifact_identities" in tables):
            db.execute(statement)
    # Triggers on the Keep tables just created need their targets read after the schema above, not before it.
    present = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for statement in KEEP_INVALIDATION_TRIGGERS:
        target = re.search(r"\bON\s+(\w+)", statement)
        if target is None:
            raise ValueError("Keep trigger has no target table")
        if target.group(1) in present:
            db.execute(statement)
    if "artifact_identities" not in tables:
        return
    queries = []
    if "doc_comments" in tables:
        queries.append("""SELECT i.path, c.created_at, 'comment'
            FROM doc_comments c JOIN artifact_identities i ON i.id=c.artifact_id
            WHERE c.author_kind='user' AND i.path IS NOT NULL AND i.path!=''""")
    if "plan_node_holds" in tables:
        queries.append("""SELECT i.path, h.created_at, 'review'
            FROM plan_node_holds h JOIN artifact_identities i ON i.id=h.owner_id
            WHERE h.kind='blocked' AND h.owner_kind='user'
              AND i.path IS NOT NULL AND i.path!=''""")
    for query in queries:
        for path, when, source in db.execute(query).fetchall():
            if "://" not in path:
                write_keep(path, kind="shown", by_id=None, source=source, db=db, at=when)
