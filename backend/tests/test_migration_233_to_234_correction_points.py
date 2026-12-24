"""Schema 233 -> 234: a correction's triage and outcome are kept per point.

These hold that an upgrade keeps every older fact as point 1, that a malformed journal row stops
neither the step nor a later insert, that the undo leaves a database the older code can use, and
that the step runs again after it.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from core.correction_learning import OUTCOME_EVENT, TRIAGE_EVENT
from infra.context_change_schema import NOTE_DETAILS_KIND, NOTE_DETAILS_SUBJECT
from infra.database import initialize_schema
from infra.database_migrations import ADDITIVE_STEPS, MIGRATIONS, migrate_to_current
from infra.migration_233_to_234_correction_points import migrate_233_to_234
from infra.outcome_events import retract_outcome_event
from infra.schema import SCHEMA_VERSION

NOW = "2026-12-01T00:00:00+00:00"
OLD_INDEXES = {"idx_learning_loop_triage_subject", "idx_learning_loop_outcome_subject"}
NOTE_INDEX = "idx_context_changes_correction_note"
EVENTS = (TRIAGE_EVENT, OUTCOME_EVENT)
#: The two indexes as every database before 234 declares them.
OLD_INDEX_SQL = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_learning_loop_triage_subject ON outcome_events(subject_key) "
    "WHERE event_name='learning_loop.correction_triage'",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_learning_loop_outcome_subject ON outcome_events(subject_key) "
    "WHERE event_name='learning_loop.correction_outcome'",
)

#: The way back to 233, as an operator runs it in one transaction. The facts of points above 1 are
#: lost. A withdrawn one is found by its key, because withdrawing it blanked its point.
UNDO = (
    "DELETE FROM outcome_events WHERE event_name IN ('learning_loop.correction_triage',"
    "'learning_loop.correction_outcome') AND dedupe_key<>event_name||':'||subject_key",
    f"DROP INDEX IF EXISTS {NOTE_INDEX}",
    *OLD_INDEX_SQL,
    "PRAGMA user_version=233",
)


def _undo(db: sqlite3.Connection) -> None:
    db.execute("BEGIN IMMEDIATE")
    for statement in UNDO:
        db.execute(statement)
    db.commit()


def _indexes(db: sqlite3.Connection) -> set[str]:
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}


def _fact(db: sqlite3.Connection, event: str, subject: str, attributes: str, suffix: str = "") -> str:
    key = f"{event}:{subject}{suffix}"
    db.execute(
        "INSERT INTO outcome_events (id,dedupe_key,event_name,source,provenance,ts,observed_ts,subject_key,attributes) "
        "VALUES (?,?,?,'agent','agent_recorded',?,?,?,?)",
        (key, key, event, NOW, NOW, subject, attributes),
    )
    return key


def _journal(db: sqlite3.Connection, details: str | None) -> None:
    db.execute(
        "INSERT INTO context_change_journal (object_kind,object_id,change_kind,summary,details_json,created_at) "
        "VALUES ('thread_context','thread-1','updated','note',?,?)", (details, NOW),
    )


def _note(subject: str) -> str:
    return f'{{"chip":null,"kind":"correction_note","correction_subject":"{subject}"}}'


def _at_233(path: Path) -> sqlite3.Connection:
    """A file database as 233 left it: the two old indexes, no note index, facts without a point."""
    db = sqlite3.connect(path)
    initialize_schema(db)
    db.execute(f"DROP INDEX {NOTE_INDEX}")
    for statement in OLD_INDEX_SQL:
        db.execute(statement)
    for subject in ("message:1", "message:2"):
        _fact(db, TRIAGE_EVENT, subject, '{"tier":"note","new_work":"no"}')
        _fact(db, OUTCOME_EVENT, subject, '{"outcome":"fixed"}')
    for details in (_note("message:1"), _note("message:2"), "{not json", None, "[]", '{"kind":"other"}'):
        _journal(db, details)
    db.execute("PRAGMA user_version=233")
    db.commit()
    return db


def _facts(db: sqlite3.Connection) -> list[tuple]:
    return db.execute("SELECT * FROM outcome_events ORDER BY dedupe_key").fetchall()


def test_the_step_is_registered_and_additive() -> None:
    assert SCHEMA_VERSION == 234 and MIGRATIONS[233] is migrate_233_to_234 and 233 in ADDITIVE_STEPS


def test_upgrade_undo_and_upgrade_again_on_a_file_database(tmp_path: Path) -> None:
    with closing(_at_233(tmp_path / "live.db")) as db:
        older = _facts(db)
        result = migrate_to_current(db, SCHEMA_VERSION)
        assert (result.from_version, result.to_version) == (233, 234)
        assert _facts(db) == older
        assert NOTE_INDEX in _indexes(db) and not OLD_INDEXES & _indexes(db)
        _journal(db, "{still not json")  # a malformed row after the step is an ordinary insert

        # Later points on both events: message:1 keeps a live point 2, message:2 a withdrawn one.
        for event in EVENTS:
            _fact(db, event, "message:1", '{"point":2}', ":point:2")
            assert retract_outcome_event(db, _fact(db, event, "message:2", '{"point":2}', ":point:2"))
            assert retract_outcome_event(db, f"{event}:message:2")  # a withdrawn point 1
        db.commit()
        point_one = [row for row in _facts(db) if ":point:" not in row[1]]

        _undo(db)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 234
        assert _facts(db) == point_one and len(point_one) == 4
        assert sum(row[-1] is not None for row in point_one) == 2  # both withdrawn point 1 facts stay
        assert OLD_INDEXES <= _indexes(db) and NOTE_INDEX not in _indexes(db)
        with pytest.raises(sqlite3.IntegrityError):
            _fact(db, TRIAGE_EVENT, "message:1", "{}", ":again")
        db.rollback()

        result.backup_path.unlink()  # named to the second, so a second upgrade could want the same name
        assert migrate_to_current(db, SCHEMA_VERSION).to_version == 234
        assert _facts(db) == point_one
        assert NOTE_INDEX in _indexes(db) and not OLD_INDEXES & _indexes(db)
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_undo_by_the_point_attribute_would_miss_a_withdrawn_point(tmp_path: Path) -> None:
    """Why the undo goes by key: withdrawing point 2 blanks its point and its row blocks the old index."""
    with closing(_at_233(tmp_path / "live.db")) as db:
        migrate_to_current(db, SCHEMA_VERSION)
        retract_outcome_event(db, _fact(db, TRIAGE_EVENT, "message:1", '{"point":2}', ":point:2"))
        db.execute("DELETE FROM outcome_events WHERE json_extract(attributes,'$.point') > 1")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(OLD_INDEX_SQL[0])


def test_an_upgraded_database_matches_a_fresh_one(tmp_path: Path) -> None:
    shape = "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
    with closing(_at_233(tmp_path / "live.db")) as db, closing(sqlite3.connect(":memory:")) as fresh:
        migrate_to_current(db, SCHEMA_VERSION)
        initialize_schema(fresh)
        assert db.execute(shape).fetchall() == fresh.execute(shape).fetchall()


def test_the_notes_are_read_through_the_index_and_only_notes_are_in_it(tmp_path: Path) -> None:
    with closing(_at_233(tmp_path / "live.db")) as db:
        migrate_to_current(db, SCHEMA_VERSION)
        read = (
            f"SELECT {NOTE_DETAILS_SUBJECT}, min(created_at) FROM context_change_journal "
            f"WHERE {NOTE_DETAILS_KIND}='correction_note' GROUP BY 1"
        )
        assert [row[0] for row in db.execute(read)] == ["message:1", "message:2"]
        assert NOTE_INDEX in " ".join(row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {read}"))


def test_a_database_without_the_two_tables_is_left_alone() -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        migrate_233_to_234(db)
        assert _indexes(db) == set()
