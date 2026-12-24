"""Asking whether an event was already set aside reads that event's row, not the whole table."""
from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from events import dead_letter
from events.envelope import EventEnvelope
from events.platform import _parked
from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_231_to_232_parked_event_index import CREATE_INDEX, migrate_231_to_232
from infra.schema import SCHEMA_VERSION

INDEX = "idx_dead_letter_event"


def _database(version: int) -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    initialize_schema(db)
    if version == 231:
        db.execute(f"DROP INDEX {INDEX}")
        db.execute("PRAGMA user_version=231")
        db.commit()
    return db


def _envelope(event_id: str, event_type: str = "pr_opened") -> EventEnvelope:
    return EventEnvelope(
        event_id=event_id, type=event_type, connector="github", facts={}, relationships=(),
        artifact_ref=None, provenance={}, event_class="informational", ownerless_ok=False,
        origin="connector",
    )


def _look_up_plan(db: sqlite3.Connection) -> list[str]:
    """The plan of the statement ``_parked`` itself runs."""
    seen: list[str] = []
    db.set_trace_callback(seen.append)
    _parked(db, _envelope("e1"))
    db.set_trace_callback(None)
    [statement] = [text for text in seen if "dead_letter_events" in text]
    return [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + statement)]


def test_the_upgrade_keeps_set_aside_events_and_stops_the_whole_table_read():
    with closing(_database(231)) as db, closing(_database(SCHEMA_VERSION)) as fresh:
        dead_letter.park("pr_opened", {"a": 1}, "no_owner", "e1", db=db)
        db.commit()
        before = [tuple(row) for row in db.execute("SELECT * FROM dead_letter_events")]
        assert _look_up_plan(db) == ["SCAN dead_letter_events"]

        assert MIGRATIONS[231] is migrate_231_to_232
        result = migrate_to_current(db, SCHEMA_VERSION)
        assert (result.from_version, result.to_version) == (231, 233)
        migrate_231_to_232(db)

        assert [tuple(row) for row in db.execute("SELECT * FROM dead_letter_events")] == before
        for each in (db, fresh):
            [step] = _look_up_plan(each)
            assert "SEARCH dead_letter_events USING" in step
            assert f"{INDEX} (internal_event=? AND external_id=?)" in step
        stored = "SELECT sql FROM sqlite_master WHERE name=?"
        assert db.execute(stored, (INDEX,)).fetchone()[0] == fresh.execute(stored, (INDEX,)).fetchone()[0]


@pytest.mark.parametrize("version", [231, SCHEMA_VERSION])
def test_the_answer_is_the_same_with_and_without_the_index(version):
    with closing(_database(version)) as db:
        dead_letter.park("pr_opened", {}, "no_owner", "e1", db=db)
        dead_letter.park("pr_opened", {}, "no_owner", None, db=db)
        assert _parked(db, _envelope("e1"))
        assert not _parked(db, _envelope("e2"))
        assert not _parked(db, _envelope("e1", "pr_closed"))


def test_a_database_without_the_table_is_left_alone():
    with closing(sqlite3.connect(":memory:")) as db:
        migrate_231_to_232(db)
        assert db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0


def test_the_step_is_frozen():
    assert CREATE_INDEX == (
        "CREATE INDEX IF NOT EXISTS idx_dead_letter_event\n"
        "        ON dead_letter_events(internal_event, external_id)"
    )
