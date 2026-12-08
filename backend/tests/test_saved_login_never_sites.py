"""A person's Never choices use the saved-login origin and stay isolated."""
import sqlite3

import pytest

import infra.saved_login_never_sites as never  # mypy resolves a new submodule only this way
from infra.migration_217_to_218_never_sites import migrate_217_to_218


@pytest.fixture
def db():
    conn = sqlite3.connect(':memory:')
    migrate_217_to_218(conn)
    yield conn
    conn.close()


def test_person_and_origin_isolation_and_idempotent_removal(db):
    never.add(db, 'one', 'https://EXAMPLE.org:443/')
    never.add(db, 'one', 'https://example.org')
    never.add(db, 'two', 'https://example.org')
    assert never.contains(db, 'one', 'https://example.org')
    assert not never.contains(db, 'one', 'https://sub.example.org')
    assert not never.contains(db, 'one', 'https://example.org:8443')
    assert never.list_sites(db, 'one') == ['https://example.org']
    never.remove(db, 'one', 'https://example.org')
    never.remove(db, 'one', 'https://example.org')
    assert not never.contains(db, 'one', 'https://example.org')
    assert never.contains(db, 'two', 'https://example.org')
