"""The index on lessons waiting to be saved: the count uses it on a fresh and an upgraded install."""

import sqlite3
from contextlib import closing

import pytest

import infra.database_migrations as migrations
from infra import placement_marks
from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION

INDEX = "idx_continuity_entries_selected"
STEP = 236


def _connect() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    return db


def _previous(db) -> None:
    initialize_schema(db)
    db.execute(f"DROP INDEX IF EXISTS {INDEX}")
    db.execute(f"PRAGMA user_version={STEP}")
    db.commit()


def _seed(db) -> None:
    """Forty threads of saved entries, a few of them waiting, the rest marked otherwise or not at all."""
    db.execute("PRAGMA foreign_keys=OFF")
    columns = [c for c in db.execute("PRAGMA table_info(threads)") if c["notnull"] and c["dflt_value"] is None]
    values = {c["name"]: "x" if "TEXT" in c["type"].upper() else 0 for c in columns}
    for thread in range(40):
        row = {**values, "id": f"thread-{thread}"}
        db.execute(f"INSERT INTO threads ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
        for entry in range(1, 26):
            state = "selected" if entry == 1 and thread % 10 == 0 else (None, "reaffirmed", "stays")[entry % 3]
            db.execute(
                "INSERT INTO continuity_entries (thread_id,history_epoch,entry_id,field,body,created_at,"
                "updated_at,placement_state,placement_revision,placement_detail) "
                "VALUES (?,0,?,'facts','{}',?,'t',?,1,?)",
                (row["id"], entry, f"t{39 - thread:02d}", state, '{"checkpoint":null,"answer":{}}'),
            )
    db.commit()


def _count_plan(db) -> list[str]:
    """The plan of the statement ``outstanding_count`` really runs."""
    run: list[str] = []
    db.set_trace_callback(run.append)
    assert placement_marks.outstanding_count(db) == 4
    db.set_trace_callback(None)
    (statement,) = run
    return [row["detail"] for row in db.execute(f"EXPLAIN QUERY PLAN {statement}")]


@pytest.mark.parametrize("analyzed", [False, True])
@pytest.mark.parametrize("upgraded", [False, True])
def test_the_waiting_count_reads_only_the_index(upgraded, analyzed):
    with closing(_connect()) as db:
        if upgraded:
            _previous(db)
            _seed(db)
            migrations.migrate_to_current(db, SCHEMA_VERSION)
        else:
            initialize_schema(db)
            _seed(db)
        if analyzed:
            db.execute("ANALYZE")
        plan = _count_plan(db)
        (entries,) = [line for line in plan if line.split()[1] == "e"]
        assert f"INDEX {INDEX}" in entries, plan


def test_an_upgrade_adds_the_fresh_index_and_changes_no_row():
    def declared(db):
        return db.execute("SELECT sql FROM sqlite_master WHERE name=?", (INDEX,)).fetchone()

    def rows(db):
        return [tuple(row) for row in db.execute("SELECT * FROM continuity_entries ORDER BY thread_id,entry_id")]

    with closing(_connect()) as fresh, closing(_connect()) as db:
        initialize_schema(fresh)
        _previous(db)
        _seed(db)
        before, queue = rows(db), placement_marks.selected_entries(db)
        assert declared(db) is None and len(queue) == 4
        migrations.migrate_to_current(db, SCHEMA_VERSION)
        assert declared(db)["sql"] == declared(fresh)["sql"]
        assert rows(db) == before
        assert placement_marks.selected_entries(db) == queue
        db.commit()
        dump, changes = list(db.iterdump()), db.total_changes
        migrations.MIGRATIONS[STEP](db)
        assert (list(db.iterdump()), db.total_changes) == (dump, changes)


def test_a_failed_step_leaves_the_dump_and_version_unchanged(monkeypatch):
    with closing(_connect()) as db:
        _previous(db)
        before = list(db.iterdump())
        real = migrations.MIGRATIONS[STEP]

        def failing(conn):
            real(conn)
            raise sqlite3.OperationalError("injected failure after the step's writes")

        monkeypatch.setitem(migrations.MIGRATIONS, STEP, failing)
        with pytest.raises(migrations.MigrationError, match="rolled back"):
            migrations.migrate_to_current(db, SCHEMA_VERSION)
        assert list(db.iterdump()) == before
        assert db.execute("PRAGMA user_version").fetchone()[0] == STEP
