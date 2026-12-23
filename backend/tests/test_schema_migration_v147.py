"""Schema 146 -> 147: immutable legacy Measurement boundary facts."""
from __future__ import annotations


from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, fresh_database, upgraded_v041


def _breaks(db):
    return [tuple(row) for row in db.execute(
        "SELECT period,kind,metric_group,reason FROM measure_breaks ORDER BY period,kind,metric_group"
    )]


def test_fresh_schema_has_no_install_history_rows() -> None:
    assert _breaks(fresh_database()) == []


def test_an_upgrade_leaves_a_history_free_install_empty() -> None:
    db = upgraded_v041()
    try:
        assert _breaks(db) == []
        assert migrate_to_current(db, SCHEMA_VERSION).migrated is False
    finally:
        db.close()


def test_upgraded_measure_breaks_match_a_fresh_install() -> None:
    assert_upgrade_matches_fresh("measure_breaks")
