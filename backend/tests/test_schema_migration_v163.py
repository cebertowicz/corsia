import json
import sqlite3


def test_coordination_titles_preserve_custom_and_ambiguous_designations():
    from infra.migration_162_to_163_coordination_titles import migrate_162_to_163

    db = sqlite3.connect(':memory:')
    db.executescript('''
        CREATE TABLE threads (id TEXT PRIMARY KEY, title TEXT, updated_at TEXT);
        CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT, conductor_thread_id TEXT);
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO threads VALUES ('ws',' workspace-conductor ','old'), ('alpha','Conductor','old'),
            ('custom','Custom','old'), ('shared','conductor','old'), ('unusual','workspace-conductor','old');
        INSERT INTO projects VALUES ('a','Alpha','alpha'), ('b','Beta','custom'),
            ('c','Gamma','shared'), ('d','Delta','shared'), ('e','Epsilon','unusual');
    ''')
    db.execute('INSERT INTO settings VALUES (?, ?)', ('corsia_agent_thread_id', json.dumps({'session_id': 'ws'})))
    migrate_162_to_163(db)
    migrate_162_to_163(db)
    assert db.execute('SELECT id,title,updated_at FROM threads ORDER BY id').fetchall() == [
        ('alpha', 'Alpha Conductor', 'old'), ('custom', 'Custom', 'old'),
        ('shared', 'conductor', 'old'), ('unusual', 'workspace-conductor', 'old'), ('ws', 'CORSIA', 'old'),
    ]
    assert db.in_transaction


def test_an_upgrade_leaves_conversation_titles_as_they_are(tmp_path):
    from infra.database_migrations import migrate_to_current
    from infra.schema import SCHEMA_VERSION
    from tests.v041_database import v041_database

    db = v041_database(tmp_path / 'corsia.db')
    try:
        db.executemany(
            "INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,'u',?,'old','old')",
            [('alpha', 'Alpha Conductor'), ('custom', 'My name'), ('plain', 'Conductor')],
        )
        db.execute("INSERT INTO projects (id,name,conductor_thread_id,created_at,updated_at) VALUES ('a','Alpha','plain','old','old')")
        db.commit()
        assert migrate_to_current(db, SCHEMA_VERSION).to_version == SCHEMA_VERSION
        rows = db.execute("SELECT id,title,updated_at FROM threads WHERE updated_at='old' ORDER BY id")
        assert [tuple(row) for row in rows] == [
            ('alpha', 'Alpha Conductor', 'old'), ('custom', 'My name', 'old'), ('plain', 'Conductor', 'old'),
        ]
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
    finally:
        db.close()
