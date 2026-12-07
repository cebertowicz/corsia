"""The Never choice is additive and isolated by person and canonical site."""
import sqlite3

from infra.migration_217_to_218_never_sites import migrate_217_to_218


def test_migration_preserves_existing_data_and_keys_by_person_and_site():
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE saved_logins (id TEXT PRIMARY KEY)')
    db.execute("INSERT INTO saved_logins VALUES ('existing')")
    migrate_217_to_218(db)
    db.execute('INSERT INTO saved_login_never_sites (person_id, site) VALUES (?, ?)', ('a', 'https://example.org'))
    db.execute('INSERT INTO saved_login_never_sites (person_id, site) VALUES (?, ?)', ('b', 'https://example.org'))
    db.execute('INSERT INTO saved_login_never_sites (person_id, site) VALUES (?, ?)', ('a', 'https://sub.example.org'))
    assert db.execute('SELECT COUNT(*) FROM saved_login_never_sites').fetchone()[0] == 3
    assert db.execute('SELECT id FROM saved_logins').fetchone()[0] == 'existing'
    try:
        db.execute('INSERT INTO saved_login_never_sites (person_id, site) VALUES (?, ?)', ('a', 'https://example.org'))
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError('duplicate person and site was accepted')
