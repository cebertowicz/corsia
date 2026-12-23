"""Document feedback DDL stays inside its caller's migration transaction."""
from contextlib import closing
import sqlite3

import pytest

from infra.database_migrations import MIGRATIONS, MigrationError, migrate_to_current
from infra.doc_feedback_schema import DOC_FEEDBACK_SCHEMA_SQL
from infra.migration_46_to_47_guidance_manifests import _GUIDANCE_47_DDL
from infra.migration_71_to_72_doc_feedback import migrate_71_to_72
from infra.schema import SCHEMA_VERSION
from infra.settings_schema import SETTINGS_SCHEMA_SQL
from tests.v041_database import V041_VERSION, v041_database


def _ddl(db):
    return db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall()


def test_every_step_keeps_the_callers_transaction_until_rollback():
    with closing(v041_database()) as db:
        before = list(db.iterdump())
        db.execute('BEGIN IMMEDIATE')
        for version in range(V041_VERSION, SCHEMA_VERSION):
            MIGRATIONS[version](db)
            assert db.in_transaction, f'step {version} ended the transaction'
        assert list(db.iterdump()) != before
        db.rollback()
        assert list(db.iterdump()) == before


@pytest.mark.parametrize('has_counters', [False, True])
def test_counter_step_keeps_writer_and_exact_ddl_with_or_without_the_table(has_counters):
    from infra.migration_167_to_168_measure_keys import _COUNTERS_168_DDL, _KEYS_DDL, migrate_167_to_168

    with closing(v041_database(version=167)) as db, closing(sqlite3.connect(':memory:')) as reference:
        if not has_counters:
            db.execute('DROP TABLE outcome_event_counters')
            db.commit()
        reference.execute(_KEYS_DDL)
        reference.execute(_COUNTERS_168_DDL)
        before = list(db.iterdump())
        db.execute('BEGIN IMMEDIATE')
        migrate_167_to_168(db)
        assert db.in_transaction
        tables = "SELECT name,sql FROM sqlite_master WHERE name IN ('measure_keys','outcome_event_counters') ORDER BY name"
        assert [tuple(row) for row in db.execute(tables)] == reference.execute(tables).fetchall()
        db.rollback()
        assert not db.in_transaction
        assert list(db.iterdump()) == before


def _partial71(db):
    # Synthetic partial schema exercises the canonical migration runner.
    db.execute(_GUIDANCE_47_DDL[1])
    db.execute(SETTINGS_SCHEMA_SQL)
    db.execute('CREATE TABLE sentinel(id TEXT PRIMARY KEY,value TEXT)')
    db.execute("INSERT INTO sentinel VALUES ('old','preserved')")
    db.execute('PRAGMA user_version=71')
    db.commit()


def test_a_later_failure_rolls_back_the_steps_before_it_and_a_retry_succeeds(monkeypatch):
    done = []

    def later_failure(db):
        # Steps 166 and 167 ran for real: the account is signed out and the new table is there.
        done.append(db.execute("SELECT state FROM vendor_accounts WHERE id='account-codex'").fetchone()[0])
        done.append(db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='measure_keys'").fetchone()[0])
        raise RuntimeError('synthetic later migration refusal')

    with closing(v041_database()) as db:
        before = list(db.iterdump())
        monkeypatch.setitem(MIGRATIONS, 168, later_failure)
        with pytest.raises(MigrationError, match='synthetic later migration refusal'):
            migrate_to_current(db, SCHEMA_VERSION)
        assert done == ['signed_out', 1]
        assert not db.in_transaction
        assert list(db.iterdump()) == before
        assert db.execute('PRAGMA user_version').fetchone()[0] == V041_VERSION

        monkeypatch.undo()
        result = migrate_to_current(db, SCHEMA_VERSION)
        assert (result.migrated, result.from_version, result.to_version) == (True, V041_VERSION, SCHEMA_VERSION)
        assert db.execute("SELECT state FROM vendor_accounts WHERE id='account-codex'").fetchone()[0] == 'signed_out'


def test_the_upgrade_commits_once_without_losing_a_table_it_does_not_know():
    with closing(v041_database()) as db:
        db.execute('CREATE TABLE sentinel(id TEXT PRIMARY KEY,value TEXT)')
        db.execute("INSERT INTO sentinel VALUES ('old','preserved')")
        db.commit()
        result = migrate_to_current(db, SCHEMA_VERSION)
        assert (result.migrated, result.from_version, result.to_version) == (True, V041_VERSION, SCHEMA_VERSION)
        assert not db.in_transaction
        assert [tuple(row) for row in db.execute('SELECT * FROM sentinel')] == [('old', 'preserved')]
        assert [row[0] for row in db.execute('SELECT id FROM doc_feedback_batches')] == ['batch-1']
        after = list(db.iterdump())
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
        assert list(db.iterdump()) == after
