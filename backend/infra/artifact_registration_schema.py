"""Artifact registration table and lookup indexes."""

ARTIFACT_REGISTRATION_SCHEMA_SQL = """
    -- tmp is retired/inert (superseded by artifact_identities.retention); kept
    -- only because SQLite ALTER TABLE cannot drop a column in place.
    CREATE TABLE IF NOT EXISTS artifact_registrations (
        id TEXT PRIMARY KEY,
        artifact_id TEXT NOT NULL REFERENCES artifact_identities(id),
        parent_thread_id TEXT NOT NULL,
        relationship_state TEXT NOT NULL DEFAULT 'owner-active',
        tmp INTEGER NOT NULL DEFAULT 0,
        surfacing TEXT NOT NULL DEFAULT 'visible' CHECK (surfacing IN ('visible', 'quiet', 'settled')),
        origin_plan_node_id TEXT, retired_at TEXT,
        metadata TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(artifact_id, parent_thread_id)
    );
    CREATE INDEX IF NOT EXISTS idx_artifact_registrations_thread
        ON artifact_registrations(parent_thread_id, updated_at DESC);
    CREATE INDEX IF NOT EXISTS idx_artifact_registrations_artifact
        ON artifact_registrations(artifact_id, relationship_state);
"""
