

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
