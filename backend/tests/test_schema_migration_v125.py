"""Schema 124 -> 125: the reviewer gate keeps the head a maintainer approved."""

from __future__ import annotations

from contextlib import closing

from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import v041_database


def test_an_upgrade_drops_the_reviewer_gate_tables_and_their_rows() -> None:
    with closing(v041_database()) as db:
        assert db.execute("SELECT COUNT(*) FROM reviewer_gate_approval").fetchone()[0] == 1
        migrate_to_current(db, SCHEMA_VERSION)

        assert db.execute("SELECT name FROM sqlite_master WHERE name LIKE 'reviewer_gate%'").fetchall() == []
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
