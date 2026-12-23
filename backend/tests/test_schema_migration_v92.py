"""Schema 92 stores a nullable deferred account-move receipt."""
from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from infra.database_migrations import MIGRATIONS
from infra.migration_91_to_92_deferred_move_receipt import migrate_91_to_92
from infra.schema import SCHEMA_VERSION
from tests.v041_database import fresh_database, upgraded_v041


@pytest.mark.parametrize('build', [fresh_database, upgraded_v041])
def test_a_deferred_account_move_is_empty_or_json(build):
    insert = "INSERT INTO thread_vendor_accounts (thread_id,provider,account_id,deferred_move) VALUES (?,?,?,?)"
    with closing(build()) as db:
        db.execute('PRAGMA foreign_keys=OFF')
        db.execute(insert, ('t', 'codex', 'a', None))
        db.execute(insert, ('t', 'claude-code', 'b', '{}'))
        with pytest.raises(sqlite3.IntegrityError, match='deferred_move'):
            db.execute(insert, ('u', 'codex', 'c', 'not-json'))
