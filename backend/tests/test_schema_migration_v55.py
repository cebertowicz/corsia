"""Schema v55 makes checkpoint FTS narrative-only."""

from __future__ import annotations

import sqlite3

from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import v041_database


def test_an_upgrade_keeps_checkpoint_search_on_the_narrative_only() -> None:
    db = v041_database()
    try:
        db.execute(
            "UPDATE checkpoints SET raw_result='narrative needle',continuity_snapshot_json='[\"continuity needle\"]'"
        )
        db.commit()
        migrate_to_current(db, SCHEMA_VERSION)

        columns = [row[1] for row in db.execute("PRAGMA table_info(checkpoints_fts)")]
        assert columns == ["raw_result"]
        assert db.execute(
            "SELECT count(*) FROM checkpoints_fts WHERE checkpoints_fts MATCH 'narrative'"
        ).fetchone()[0] == 1
        assert db.execute(
            "SELECT count(*) FROM checkpoints_fts WHERE checkpoints_fts MATCH 'continuity'"
        ).fetchone()[0] == 0
    finally:
        db.close()
