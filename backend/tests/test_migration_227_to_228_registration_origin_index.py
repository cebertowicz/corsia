"""Schema 227 -> 228: artifact registrations indexed by the plan task they were made under.

Settling a plan task retires the rows registered under it while the write lock is held. These hold
that every upgraded database gets the index in the declared definition, that a failed upgrade leaves
nothing behind, that both retirement statements search by it, and that it changes no row or event.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from infra import database_migrations
from infra.database_migrations import ADDITIVE_STEPS, MIGRATIONS, MigrationError, migrate_to_current
from infra.migration_227_to_228_registration_origin_index import CREATE_INDEX, INDEX, migrate_227_to_228
from infra.schema import SCHEMA_SQL, SCHEMA_VERSION
from registry import node_retirement
from registry.node_retirement import retire_registrations_for_node


class _Recording(sqlite3.Connection):
    """Keeps each statement with its bound parameters, so a test can explain what really ran."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ran: list[tuple[str, tuple]] = []

    def execute(self, sql, parameters=()):
        self.ran.append((sql, tuple(parameters)))
        return super().execute(sql, parameters)


def _fresh(path=":memory:") -> _Recording:
    db = sqlite3.connect(path, factory=_Recording)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA_SQL)
    return db


def _stored(db) -> str | None:
    row = db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (INDEX,)).fetchone()
    return row and " ".join(row[0].split())


def _register(db, key: str, node: str | None, *, state="owner-active", surfacing="visible",
              integration="workspace", type_="document") -> None:
    db.execute(
        "INSERT INTO artifact_identities (id,integration,type,external_id,metadata,created_at,updated_at) "
        "VALUES (?,?,?,?,'{}','t0','t0')", (f"a-{key}", integration, type_, f"x-{key}"))
    db.execute(
        "INSERT INTO artifact_registrations (id,artifact_id,parent_thread_id,relationship_state,surfacing,"
        "origin_plan_node_id,created_at,updated_at) VALUES (?,?,'thread',?,?,?,'t0','t0')",
        (f"r-{key}", f"a-{key}", state, surfacing, node))


def _seed(db) -> None:
    """One task's rows, inserted out of id order, beside another task's row and one with no task."""
    _register(db, "5-visible", "node")
    _register(db, "1-pinned", "node", state="owner-pinned")
    _register(db, "4-quiet", "node", surfacing="quiet")
    _register(db, "2-open-pr", "node", integration="github", type_="pull-request")
    _register(db, "3-visible", "node")
    _register(db, "0-other-task", "other")
    _register(db, "6-no-task", None)
    db.commit()


def _retire(db) -> int:
    return retire_registrations_for_node(db, node_id="node", trigger="accepted", causal_event_id="cause")


def test_the_step_is_registered_as_additive() -> None:
    assert SCHEMA_VERSION == 231
    assert MIGRATIONS[227] is migrate_227_to_228 and 227 in ADDITIVE_STEPS


def test_an_upgraded_database_stores_the_definition_a_fresh_one_does() -> None:
    fresh, upgraded = _fresh(), _fresh()
    upgraded.execute(f"DROP INDEX {INDEX}")
    assert _stored(upgraded) is None

    migrate_227_to_228(upgraded)

    # SQLite stores the statement without ``IF NOT EXISTS``.
    declared = " ".join(CREATE_INDEX.replace("IF NOT EXISTS ", "").split())
    assert _stored(upgraded) == _stored(fresh) == declared


def test_a_second_run_changes_nothing() -> None:
    db = _fresh()
    _seed(db)
    before = list(db.iterdump())
    migrate_227_to_228(db)
    assert list(db.iterdump()) == before


@pytest.mark.parametrize("table", ["settings (key TEXT)", "artifact_registrations (id TEXT)"])
def test_a_database_without_the_table_or_column_is_left_alone(table) -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(f"CREATE TABLE {table}")
        migrate_227_to_228(db)
        assert _stored(db) is None


def test_a_failed_upgrade_rolls_back_whole_and_the_next_one_succeeds(tmp_path, monkeypatch) -> None:
    """Through the real runner, on a file, failing after the step has created the index."""
    path = tmp_path / "corsia.db"
    with closing(_fresh(path)) as db:
        _seed(db)
        db.execute(f"DROP INDEX {INDEX}")
        db.execute("PRAGMA user_version=227")
        db.commit()
        before = list(db.iterdump())
    created = []
    # Backup names have second resolution and are never overwritten, so the two runs need their own.
    stamps = iter(datetime(2026, 1, 1, 0, minute, tzinfo=timezone.utc) for minute in range(60))
    monkeypatch.setattr(database_migrations, "datetime", SimpleNamespace(now=lambda tz=None: next(stamps)))

    def creates_then_fails(conn: sqlite3.Connection) -> None:
        migrate_227_to_228(conn)
        created.append(_stored(conn))
        raise RuntimeError("step exploded")

    with monkeypatch.context() as patch, closing(sqlite3.connect(path)) as db:
        patch.setitem(MIGRATIONS, 227, creates_then_fails)
        with pytest.raises(MigrationError, match="rolled back, database unchanged"):
            migrate_to_current(db, SCHEMA_VERSION)
    assert created and created[0] is not None

    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 227
        assert _stored(db) is None
        assert list(db.iterdump()) == before

        result = migrate_to_current(db, SCHEMA_VERSION)
        assert (result.migrated, result.from_version, result.to_version) == (True, 227, 231)
        assert _stored(db) is not None
        assert db.execute("SELECT count(*) FROM artifact_registrations").fetchone()[0] == 7


def _registration_plans(*, indexed: bool) -> dict[str, str]:
    """How SQLite reads ``artifact_registrations`` in each statement one retirement really runs.

    A database per call: a connection caches a prepared EXPLAIN and does not plan it again when an
    index is dropped.
    """
    db = _fresh()
    if not indexed:
        db.execute(f"DROP INDEX {INDEX}")
    _seed(db)
    db.ran.clear()
    assert _retire(db) == 4
    ran = [(sql, params) for sql, params in db.ran if "artifact_registrations AS r" in sql]
    db.rollback()
    # No planner statistics: the plan has to hold on a database that never ran ANALYZE.
    assert db.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_stat1'").fetchone() is None
    plans = {}
    for sql, params in ran:
        details = [row["detail"] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()]
        plans[sql.split()[0]] = next(line for line in details if line.split()[1] == "r")
    return plans


def test_both_retirement_statements_search_by_the_index() -> None:
    search = f"SEARCH r USING INDEX {INDEX} (origin_plan_node_id=?)"
    assert _registration_plans(indexed=True) == {"SELECT": search, "UPDATE": search}

    # The control: without the index neither statement can look its rows up.
    without = _registration_plans(indexed=False)
    assert set(without) == {"SELECT", "UPDATE"}
    assert all(line.startswith("SCAN r") for line in without.values()), without


def test_retiring_a_task_writes_the_same_rows_and_events_with_and_without_the_index(monkeypatch) -> None:
    monkeypatch.setattr(node_retirement, "_now", lambda: "t1")
    results = []
    for indexed in (True, False):
        db = _fresh()
        if not indexed:
            db.execute(f"DROP INDEX {INDEX}")
        _seed(db)
        count = _retire(db)
        rows = [tuple(row) for row in db.execute("SELECT * FROM artifact_registrations ORDER BY rowid")]
        events = [tuple(row) for row in db.execute(
            "SELECT rowid,* FROM artifact_registration_events ORDER BY rowid")]
        order = [row[0] for row in db.execute(
            "SELECT artifact_id FROM artifact_registration_events ORDER BY rowid")]
        shown = {row["id"]: (row["surfacing"], row["retired_at"])
                 for row in db.execute("SELECT id,surfacing,retired_at FROM artifact_registrations")}
        results.append((count, rows, events, order, shown))

    assert results[0] == results[1]
    count, _, _, order, shown = results[0]
    assert count == 4
    assert order == ["a-1-pinned", "a-3-visible", "a-4-quiet", "a-5-visible"]
    assert shown == {
        "r-0-other-task": ("visible", None),
        "r-1-pinned": ("visible", "t1"),
        "r-2-open-pr": ("visible", None),
        "r-3-visible": ("settled", "t1"),
        "r-4-quiet": ("quiet", "t1"),
        "r-5-visible": ("settled", "t1"),
        "r-6-no-task": ("visible", None),
    }
