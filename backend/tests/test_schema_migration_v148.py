"""Schema 147 -> 148: one triage fact and one terminal outcome per correction subject."""
from __future__ import annotations

import sqlite3

import pytest

from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import fresh_database, v041_database

_INDEXES = ("idx_learning_loop_outcome_subject", "idx_learning_loop_triage_subject")


def _indexes(db) -> list[str]:
    return sorted(
        row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_learning_loop_%'"
        )
    )


def _fact(db, event_name: str, subject: str, key: str) -> None:
    db.execute(
        "INSERT INTO outcome_events (id,dedupe_key,event_name,source,provenance,observed_ts,ts,subject_key,attributes) "
        "VALUES (?,?,?,'corsia','agent_recorded','t','t',?,'{}')",
        (key, key, event_name, subject),
    )


def test_fresh_schema_has_both_indexes() -> None:
    assert _indexes(fresh_database()) == sorted(_INDEXES)


def test_an_upgrade_keeps_correction_facts_and_enforces_one_per_subject() -> None:
    db = v041_database()
    try:
        _fact(db, "learning_loop.correction_triage", "message:one", "a")
        _fact(db, "learning_loop.correction_outcome", "message:one", "b")
        _fact(db, "measurement.correction", "message:one", "c")
        db.commit()
        migrate_to_current(db, SCHEMA_VERSION)
        assert _indexes(db) == sorted(_INDEXES)
        assert [row[0] for row in db.execute("SELECT id FROM outcome_events ORDER BY id")] == ["a", "b", "c"]
        with pytest.raises(sqlite3.IntegrityError):
            _fact(db, "learning_loop.correction_triage", "message:one", "d")
        with pytest.raises(sqlite3.IntegrityError):
            _fact(db, "learning_loop.correction_outcome", "message:one", "e")
        _fact(db, "measurement.correction", "message:one", "f")  # other events are not constrained
        assert migrate_to_current(db, SCHEMA_VERSION).migrated is False
    finally:
        db.close()
