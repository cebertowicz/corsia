"""Schema 216 -> 217: Keep marks, rollout and cleanup-removal history.

Derived data: rollout.rolled_out_at is the migration time. file_keeps.path is
resolved from the identity path; kept_at comes from comment/ask creation;
kept_by_kind is shown, kept_by_id is NULL, and source identifies comment or
review. For a path with several records, only the latest mark is retained.
file_keep_generation.value counts backfill writes; entry-fact and removal tables
start empty.
"""

from infra.keep_schema import KEEP_SCHEMA_SQL, KEEP_INVALIDATION_TRIGGERS
from registry.keep_store import write_keep


def migrate_216_to_217(db) -> None:
    for statement in KEEP_SCHEMA_SQL.split(";"):
        if statement.strip():
            db.execute(statement)
    for statement in KEEP_INVALIDATION_TRIGGERS:
        db.execute(statement)
    rows = db.execute("""
        SELECT i.path, c.created_at AS kept_at, 'comment' AS source
          FROM doc_comments c JOIN artifact_identities i ON i.id=c.artifact_id
         WHERE c.author_kind='user' AND i.path IS NOT NULL AND i.path!=''
        UNION ALL
        SELECT i.path, h.created_at AS kept_at, 'review' AS source
          FROM plan_node_holds h JOIN artifact_identities i ON i.id=h.owner_id
         WHERE h.kind='blocked' AND h.owner_kind='user'
           AND i.path IS NOT NULL AND i.path!=''
    """).fetchall()
    for path, when, source in rows:
        if "://" not in path:
            write_keep(path, kind="shown", by_id=None, source=source, db=db, at=when)
