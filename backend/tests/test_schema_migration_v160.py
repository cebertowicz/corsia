"""Schema 159 -> 160: rename persisted untrusted worker confinement."""

import json
import sqlite3

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_159_to_160_untrusted_confinement import migrate_159_to_160
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, v041_database


def test_an_upgrade_keeps_session_confinement_records_as_stored():
    db = v041_database()
    stored = {
        "confined": '{"claude_invocation":{"confinement":"untrusted","add_dirs":["/src"]}}',
        "open": '{"claude_invocation":{"confinement":"none"}}',
        "malformed": 'not json',
    }
    try:
        for name, metadata in stored.items():
            db.execute(
                "INSERT INTO artifact_identities (id,integration,type,external_id,metadata,created_at,updated_at) "
                "VALUES (?,'claude-code','session',?,?,'t','t')", (name, name, metadata),
            )
        db.commit()
        migrate_to_current(db, SCHEMA_VERSION)
        kept = db.execute("SELECT id,metadata FROM artifact_identities WHERE integration='claude-code'")
        assert {row[0]: row[1] for row in kept} == stored
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
    finally:
        db.close()
    assert_upgrade_matches_fresh("threads", "artifact_identities")
