"""External ID index preserves identity lookup order on migration and fresh installs."""
import sqlite3

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_215_to_216_artifact_external_index import migrate_215_to_216
from infra.schema import SCHEMA_VERSION
from registry.artifact_record import identity_row_for


def test_migration_preserves_collision_and_uses_indexes():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    initialize_schema(db)
    db.execute('DROP INDEX idx_artifact_identities_external_id')
    db.executemany(
        "INSERT INTO artifact_identities (id,integration,type,external_id,created_at,updated_at) "
        "VALUES (?, 'workspace', 'document', ?, 't', 't')",
        [('first', 'collision'), ('collision', 'other')],
    )
    db.execute('PRAGMA user_version=215')
    db.commit()
    assert identity_row_for('collision', db=db)['id'] == 'first'
    assert MIGRATIONS[215] is migrate_215_to_216
    result = migrate_to_current(db, SCHEMA_VERSION)
    assert (result.from_version, result.to_version) == (215, 219)
    assert identity_row_for('collision', db=db)['id'] == 'first'
    plan = [row[3] for row in db.execute(
        'EXPLAIN QUERY PLAN SELECT * FROM artifact_identities '
        'WHERE id=? OR external_id=? ORDER BY rowid', ('collision', 'collision'))]
    assert any('MULTI-INDEX OR' in line for line in plan)
    assert sum('SEARCH artifact_identities' in line for line in plan) == 2
    assert any('USE TEMP B-TREE FOR ORDER BY' in line for line in plan)
    migrate_215_to_216(db)
    assert db.execute('SELECT count(*) FROM artifact_identities').fetchone()[0] == 2
    fresh = sqlite3.connect(':memory:')
    initialize_schema(fresh)
    sql = "SELECT sql FROM sqlite_master WHERE name='idx_artifact_identities_external_id'"
    assert db.execute(sql).fetchone()[0] == fresh.execute(sql).fetchone()[0]


def test_migration_without_identity_table():
    db = sqlite3.connect(':memory:')
    migrate_215_to_216(db)
