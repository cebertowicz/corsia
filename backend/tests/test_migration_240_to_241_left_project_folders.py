"""The step that notes whose the records are in a folder their project left before leaving was noted."""

import json
import sqlite3
from contextlib import closing

import pytest

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_240_to_241_left_project_folders import migrate_240_to_241
from infra.schema import SCHEMA_VERSION

_ROOT = "workspace://stable-id/"


def _previous(db, *, projects=(("alpha", "Alpha", _ROOT + "projects/alpha-new"), ("beta", "Beta", _ROOT + "projects/beta"))) -> None:
    initialize_schema(db)
    db.executemany("INSERT INTO projects (id,name,path,created_at,updated_at) VALUES (?,?,?,'t','t')", projects)
    db.executemany(
        "INSERT INTO threads (id,user_id,created_at,updated_at,project_id) VALUES (?,'u','t','t',?)",
        [("a1", "alpha"), ("a2", "alpha"), ("b1", "beta"), ("w1", None)])
    db.execute("PRAGMA user_version=240")
    db.commit()


def _record(db, external_id: str, threads: list[str], *, metadata: str | None = '{"zone":"workspace"}', state="active") -> str:
    record = f"r{db.execute('SELECT COUNT(*) FROM artifact_identities').fetchone()[0]}"
    db.execute(
        "INSERT INTO artifact_identities (id,integration,type,external_id,state,metadata,created_at,updated_at)"
        " VALUES (?,'workspace','document',?,?,?,'t','then')", (record, external_id, state, metadata))
    db.executemany(
        "INSERT INTO artifact_registrations (id,artifact_id,parent_thread_id,created_at,updated_at) VALUES (?,?,?,'t','t')",
        [(f"{record}-{thread}", record, thread) for thread in threads])
    db.commit()
    return record


def _rows(db) -> list[tuple]:
    return [tuple(row) for row in db.execute("SELECT * FROM artifact_identities ORDER BY id")]


def test_a_record_in_a_folder_its_project_left_is_noted_as_that_projects():
    with closing(sqlite3.connect(":memory:")) as db:
        _previous(db)
        record = _record(db, _ROOT + "projects/alpha/shared/plan.md", ["a1", "a2"])

        assert migrate_to_current(db, SCHEMA_VERSION).migrated

        metadata, updated = db.execute("SELECT metadata,updated_at FROM artifact_identities WHERE id=?", (record,)).fetchone()
        assert (json.loads(metadata), updated) == ({"zone": "workspace", "left_by_project": "alpha"}, "then")


LEFT_ALONE = {
    "agents of two projects": ("projects/alpha/plan.md", ["a1", "b1"], {}),
    "an agent of no project as well": ("projects/alpha/plan.md", ["a1", "w1"], {}),
    "a thread that is gone as well": ("projects/alpha/plan.md", ["a1", "gone"], {}),
    "no thread": ("projects/alpha/plan.md", [], {}),
    "a folder a project has": ("projects/beta/plan.md", ["a1"], {}),
    "outside projects": ("shared/projects/alpha/plan.md", ["a1"], {}),
    "a file directly in projects": ("projects/plan.md", ["a1"], {}),
    "noted already": ("projects/alpha/plan.md", ["a1"], {"metadata": '{"zone":"workspace","left_by_project":"beta"}'}),
    "no zone": ("projects/alpha/plan.md", ["a1"], {"metadata": "{}"}),
    "unreadable metadata": ("projects/alpha/plan.md", ["a1"], {"metadata": "{"}),
    "no metadata": ("projects/alpha/plan.md", ["a1"], {"metadata": None}),
    "retired": ("projects/alpha/plan.md", ["a1"], {"state": "retired"}),
}


@pytest.mark.parametrize("case", LEFT_ALONE)
def test_a_record_whose_project_is_not_told_stays_as_it_is(case):
    path, threads, stored = LEFT_ALONE[case]
    with closing(sqlite3.connect(":memory:")) as db:
        _previous(db)
        _record(db, _ROOT + path, threads, **stored)
        before = _rows(db)

        migrate_240_to_241(db)

        assert _rows(db) == before


@pytest.mark.parametrize("name, path, folder", [
    ("Alpha Works", None, "alpha-works"),
    ("Renamed", "/somewhere/else/alpha%20works", "alpha%2520works"),
    ("Alpha", _ROOT + "projects/alpha%20works", "alpha%20works"),
])
def test_a_folder_a_project_may_still_be_placed_in_is_not_a_left_one(name, path, folder):
    with closing(sqlite3.connect(":memory:")) as db:
        _previous(db, projects=(("alpha", name, path), ("beta", "Beta", None)))
        _record(db, f"{_ROOT}projects/{folder}/plan.md", ["a1"])
        before = _rows(db)

        migrate_240_to_241(db)

        assert _rows(db) == before


def test_the_step_runs_twice_and_skips_a_partial_database():
    assert MIGRATIONS[240] is migrate_240_to_241
    with closing(sqlite3.connect(":memory:")) as db:
        migrate_240_to_241(db)
        _previous(db)
        _record(db, _ROOT + "projects/alpha/plan.md", ["a1"])
        migrate_240_to_241(db)
        once = _rows(db)
        migrate_240_to_241(db)
        assert _rows(db) == once
