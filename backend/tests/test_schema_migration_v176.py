"""The startup migration removes stored quotes while preserving plan intent."""

from contextlib import closing

from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_175_to_176_drop_plan_quotes import migrate_175_to_176
from infra.schema import SCHEMA_VERSION
from tests.v041_database import v041_database


def test_an_upgrade_preserves_plan_intent_and_removes_quotes():
    with closing(v041_database()) as db:
        db.execute("UPDATE plan_nodes SET intent='Goal' WHERE id='node-1'")
        db.execute("INSERT INTO plan_node_intent_words VALUES ('node-1', 'person', 'message', 'm', 'Old quote', 'origin', 1, 't')")
        db.commit()

        assert MIGRATIONS[175] is migrate_175_to_176
        migrate_to_current(db, SCHEMA_VERSION)
        assert tuple(db.execute("SELECT intent, acceptance_criteria FROM plan_nodes WHERE id='node-1'").fetchone()) == ('Goal', 'Shown')
        assert db.execute("SELECT name FROM sqlite_master WHERE name='plan_node_intent_words'").fetchone() is None
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == 'ok'
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
