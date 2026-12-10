"""Fill artifact tables omitted by older minimal migration fixtures.

These fixtures predate the registry; the real predecessor schema already has
these tables before the Keep migration runs.
"""
from infra.artifact_identity_schema import ARTIFACT_IDENTITY_SCHEMA_SQL
from infra.artifact_registration_schema import ARTIFACT_REGISTRATION_SCHEMA_SQL
from infra.project_policy_schema import PROJECT_REPO_POLICY_TABLE_SQL


def add_registry_tables(db):
    db.executescript(ARTIFACT_IDENTITY_SCHEMA_SQL + ARTIFACT_REGISTRATION_SCHEMA_SQL)
    db.execute(PROJECT_REPO_POLICY_TABLE_SQL)
    db.execute("CREATE TABLE IF NOT EXISTS plan_node_holds (id TEXT PRIMARY KEY, kind TEXT, "
               "owner_kind TEXT, owner_id TEXT, created_at TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS doc_comments (id TEXT PRIMARY KEY, artifact_id TEXT, "
               "author_kind TEXT, created_at TEXT)")
    columns = {row[1] for row in db.execute("PRAGMA table_info(threads)")}
    if columns and "spawned_by" not in columns:
        db.execute("ALTER TABLE threads ADD COLUMN spawned_by TEXT")
