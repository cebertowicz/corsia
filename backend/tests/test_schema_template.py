from __future__ import annotations

import sqlite3
import time
from contextlib import closing

import pytest

from tests.schema_template import new_database

_NOW = "SELECT strftime('%Y-%m-%dT%H:%M:%fZ','now')"
_PRAGMAS = ("journal_mode", "user_version", "application_id", "page_size", "auto_vacuum", "encoding")


def _contents(path):
    with closing(sqlite3.connect(path)) as conn:
        schema = conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name").fetchall()
        rows = {name: conn.execute(f'SELECT * FROM "{name}"').fetchall()
                for kind, name, _, _ in schema if kind == "table"}
        pragmas = {name: conn.execute(f"PRAGMA {name}").fetchone()[0] for name in _PRAGMAS}
    return schema, rows, pragmas


@pytest.mark.parametrize("can_clone", [True, False], ids=["clone", "plain-copy"])
def test_a_copied_database_is_the_one_the_script_builds(tmp_path, monkeypatch, can_clone):
    from infra import schema, sqlite_clone

    refused = []
    if not can_clone:
        def refuse(_source, target):
            refused.append(target.name)
            raise sqlite_clone.CloneUnsupported("this volume cannot clone")

        monkeypatch.setattr(sqlite_clone, "_clone_file", refuse)

    new_database(tmp_path / "builds-the-template.db")
    time.sleep(0.01)  # so a time carried over from the template would be older than ``before``
    with closing(sqlite3.connect(":memory:")) as clock:
        before = clock.execute(_NOW).fetchone()[0]
    with closing(sqlite3.connect(tmp_path / "script.db")) as conn:
        conn.executescript(schema.SCHEMA_SQL)
        conn.commit()
    new_database(tmp_path / "copy.db")

    script_schema, script_rows, script_pragmas = _contents(tmp_path / "script.db")
    copy_schema, copy_rows, copy_pragmas = _contents(tmp_path / "copy.db")
    assert copy_schema == script_schema
    assert copy_pragmas == script_pragmas
    # A row added by the script may depend on when it ran: decide in ``schema_template``
    # whether each copy has to restamp it, then add its table here.
    assert {name for name, rows in script_rows.items() if rows} == {"file_keep_generation", "file_cleanup_rollout"}
    [(_, stamped)] = script_rows.pop("file_cleanup_rollout")
    [(_, restamped)] = copy_rows.pop("file_cleanup_rollout")
    assert before <= stamped and before <= restamped
    assert copy_rows == script_rows

    monkeypatch.setattr(schema, "SCHEMA_SQL", schema.SCHEMA_SQL + "\nCREATE TABLE added_later (id INTEGER);")
    new_database(tmp_path / "changed.db")
    assert "added_later" in _contents(tmp_path / "changed.db")[1]
    assert refused == ([] if can_clone else ["builds-the-template.db", "copy.db", "changed.db"])
