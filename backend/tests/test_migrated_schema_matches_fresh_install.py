"""An upgraded database and a fresh install carry the same tables and indexes.

#4042 added four indexes to `SCHEMA_SQL` that no migration step created, so an
upgraded database silently kept the query plans a fresh install had dropped:
`idx_messages_session`, `idx_messages_turn_calls`, `idx_threads_user` and
`idx_active_turns_session`. Upgraded installs never asked for them again and
nothing reported the gap. This walks the real ladder from the oldest complete
database fixture to `SCHEMA_VERSION` and compares the two databases' objects, so
the next index added to `SCHEMA_SQL` fails here unless a step creates it too.

The ladder's oldest version is 6, but the fixture for it
(`tests.test_schema_migration_v7.LEGACY_SCHEMA_6`) is a snapshot of only the
checkpoint tables that step touches; the runner refuses it, because the tables
it validates at step 7 were never in it. `fixtures/canonical_dev78.sql` is the
oldest fixture that is a whole database, so the walk starts there.
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from infra.database import initialize_schema
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION

_FIXTURE = Path(__file__).parent / "fixtures" / "canonical_dev78.sql"
#: The digest `tests/test_account_schema_migrations.py` pins for the same file:
#: this test compares shapes, so a rewritten fixture would compare silently.
_FIXTURE_DIGEST = "2cf7e22968d668eed6de7232ccb63f9efb7a6e0c4e026d816780ec9d1634544c"
_FIXTURE_VERSION = 78

#: Objects an upgraded database may legitimately lack, each with the reason it
#: is expected. Empty on current dev, and that is the point: a new entry needs a
#: real reason, not a way to make the comparison pass.
EXPECTED_MISSING_ON_UPGRADE: dict[str, str] = {}


def _objects(conn: sqlite3.Connection) -> tuple[set[str], set[str]]:
    """The table and index names `sqlite_master` reports for this database."""
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    indexes = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='index' AND name NOT LIKE 'sqlite_%'"
        )
    }
    return tables, indexes


@pytest.fixture
def upgraded(tmp_path: Path) -> sqlite3.Connection:
    """A database at the oldest complete fixture version, run up the real ladder."""
    source = _FIXTURE.read_bytes()
    assert hashlib.sha256(source).hexdigest() == _FIXTURE_DIGEST
    path = tmp_path / "upgraded.db"
    conn = sqlite3.connect(path)
    try:
        conn.executescript(source.decode())
        assert conn.execute("PRAGMA user_version").fetchone()[0] == _FIXTURE_VERSION
        migrate_to_current(conn, SCHEMA_VERSION)
    except BaseException:
        conn.close()
        raise
    return conn


def test_upgrade_and_fresh_install_carry_the_same_objects(upgraded):
    fresh = sqlite3.connect(":memory:")
    try:
        initialize_schema(fresh)
        upgraded_tables, upgraded_indexes = _objects(upgraded)
        fresh_tables, fresh_indexes = _objects(fresh)
    finally:
        fresh.close()

    tables = upgraded_tables ^ fresh_tables
    indexes = upgraded_indexes ^ fresh_indexes
    unexpected_tables = sorted(name for name in tables if name not in EXPECTED_MISSING_ON_UPGRADE)
    unexpected_indexes = sorted(name for name in indexes if name not in EXPECTED_MISSING_ON_UPGRADE)
    assert not unexpected_tables and not unexpected_indexes, (
        "An upgraded database and a fresh install disagree, so one of them serves "
        "queries the other cannot plan. Give every difference a migration step, or "
        "an entry in EXPECTED_MISSING_ON_UPGRADE with its reason. "
        f"tables={unexpected_tables} indexes={unexpected_indexes}"
    )