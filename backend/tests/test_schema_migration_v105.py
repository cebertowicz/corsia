"""Schema 104 -> 105: when a continuity entry was last reviewed."""
from __future__ import annotations

from contextlib import closing

from tests.v041_database import assert_upgrade_matches_fresh, upgraded_v041


def _columns(db) -> list[str]:
    return [row[1] for row in db.execute("PRAGMA table_info(continuity_entries)")]


def test_an_upgraded_database_has_the_review_time_column():
    with closing(upgraded_v041()) as db:
        assert "reviewed_at" in _columns(db)
    assert_upgrade_matches_fresh("continuity_entries")
