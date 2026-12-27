"""The upgrade renames the last two stored names that called a CORSIA thread a session."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest

import infra.migration_232_to_233_stored_thread_names as step
from core import lesson_report_sources
from infra import conductor, corsia_agent
from infra.database_migrations import (
    MIGRATIONS,
    MigrationError,
    migrate_to_current,
    pre_migration_backups,
)
from infra.input_admission import accept_thread_input
from tests.v041_database import fresh_database, v041_database

SETTING = "corsia_agent_thread_id"
OLD, NEW = "touch_session_on_insert", "touch_thread_on_insert"

#: What a person's input, an agent's or event's, and one with awkward attachment text save.
OPTIONS: dict[str, dict] = {
    "person": {"native_mode": "ws", "attachments": [], OLD: True, "broadcast_input": True},
    "event": {"native_mode": "event", "attachments": [], OLD: None},
    "awkward": {
        "attachments": [{"name": 'caf\u00e9 \u2028 "q" \\ \U0001f600', "size": 12345678901234567890,
                         "ratio": 0.1, OLD: "nested"}],
        OLD: True,
    },
}
STATES = ("queued", "delivered")


def _renamed(options: dict) -> dict:
    return {NEW if key == OLD else key: value for key, value in options.items()}


def _set_agent(db: sqlite3.Connection, value: str | None) -> None:
    db.execute("DELETE FROM settings WHERE key=?", (SETTING,))
    if value is not None:
        db.execute("INSERT INTO settings (key,value,updated_at) VALUES (?,?,'t')", (SETTING, value))
    db.commit()


def _setting(db: sqlite3.Connection) -> tuple | None:
    row = db.execute("SELECT value,updated_at FROM settings WHERE key=?", (SETTING,)).fetchone()
    return tuple(row) if row else None


def _saved_options(db: sqlite3.Connection) -> dict[str, str | None]:
    return {row[0]: row[1] for row in db.execute("SELECT id,delivery_options FROM messages")}


def _thread(db: sqlite3.Connection) -> str:
    return db.execute("SELECT id FROM threads ORDER BY id LIMIT 1").fetchone()[0]


def _send(db: sqlite3.Connection, message_id: str, options: dict):
    """One input through the real admission, as a first send or a resend."""
    return accept_thread_input(
        _thread(db), role="user", content=f"text of {message_id}", intent="apply_now",
        message_id=message_id, delivery_options=options, admit_while_fenced=True, db=db,
    )


def _database_before(path=":memory:") -> sqlite3.Connection:
    """Data version 232 with every kind of input saved under the old name, waiting and delivered."""
    db = v041_database(path, version=232)
    for kind, options in OPTIONS.items():
        for state in STATES:
            _send(db, f"{kind}-{state}", options)
    _send(db, "no-option", {"native_mode": "event"})
    db.execute("UPDATE messages SET delivery_state='delivered' WHERE id LIKE '%-delivered'")
    db.commit()
    return db


@pytest.mark.parametrize("agent", ["designated", "cleared"])
def test_the_oldest_accepted_database_is_converted(agent):
    with closing(v041_database()) as db:
        designated = _thread(db) if agent == "designated" else None
        _set_agent(db, json.dumps({"session_id": designated}))
        first = db.execute("SELECT COALESCE(MAX(input_order),0) FROM messages").fetchone()[0] + 1
        saved = [(kind, state) for kind in OPTIONS for state in STATES]
        for order, (kind, state) in enumerate(saved, start=first):
            db.execute(
                "INSERT INTO messages (id,thread_id,role,content,created_at,input_order,"
                "delivery_state,delivery_options) VALUES (?,?,'user','x','t',?,?,?)",
                (f"{kind}-{state}", _thread(db), order, state, json.dumps(OPTIONS[kind])),
            )
        # Options without an input position: no resend can match such a row, so it stays as it is.
        db.execute(
            "INSERT INTO messages (id,thread_id,role,content,created_at,delivery_state,delivery_options) "
            "VALUES ('no-position',?,'user','x','t','delivered',?)",
            (_thread(db), json.dumps(OPTIONS["person"])),
        )
        db.commit()
        converted = {f"{kind}-{state}" for kind, state in saved}
        others = {key: value for key, value in _saved_options(db).items() if key not in converted}

        migrate_to_current(db, 233)

        after = _saved_options(db)
        for kind, state in saved:
            assert json.loads(after[f"{kind}-{state}"]) == _renamed(OPTIONS[kind])
        assert "no-position" in others and {key: after[key] for key in others} == others
        assert _setting(db) == (json.dumps({"thread_id": designated}), "t")
        assert corsia_agent.get_corsia_agent(db=db) == designated


def test_a_resend_after_the_upgrade_is_still_the_same_input():
    """The server builds the options, so a resend after the upgrade carries the new name."""
    with closing(_database_before()) as db:
        inputs = [(f"{kind}-{state}", _renamed(options)) for kind, options in OPTIONS.items() for state in STATES]
        for message_id, options in inputs:
            with pytest.raises(ValueError, match="different payload"):
                _send(db, message_id, options)

        migrate_to_current(db, 233)

        for message_id, options in inputs:
            assert _send(db, message_id, options).duplicate


@pytest.mark.parametrize(("stored", "expected"), [
    ('{"session_id": "abc"}', '{"thread_id": "abc"}'),
    ('{"session_id": null}', '{"thread_id": null}'),
    ('{"session_id":  "abc", "x": 1}', '{"thread_id": "abc", "x": 1}'),
    *((value, value) for value in (
        None, "{}", "", "not json", "[1]", '"s"', "null", '{"session_id": 5}', '{"session_id": " "}',
        '{"thread_id":  "new"}', '{"thread_id": "new", "session_id": "old"}', b"\xff",
    )),
])
def test_only_a_setting_the_old_build_could_read_is_converted(stored, expected):
    with closing(fresh_database()) as db:
        _set_agent(db, stored)
        for _run in range(2):
            step.migrate_232_to_233(db)
            assert _setting(db) == (None if expected is None else (expected, "t"))


def test_a_second_run_changes_no_input():
    with closing(_database_before()) as db:
        step.migrate_232_to_233(db)
        once = _saved_options(db)
        assert sum(NEW in (value or "") for value in once.values()) == len(OPTIONS) * len(STATES)
        step.migrate_232_to_233(db)
        assert _saved_options(db) == once


def test_a_failure_inside_the_step_leaves_the_old_names_and_the_next_start_converts(tmp_path, monkeypatch):
    with closing(_database_before(tmp_path / "corsia.db")) as db:
        _set_agent(db, '{"session_id": "abc"}')
        before = _saved_options(db)

        def fails(conn):
            step.migrate_232_to_233(conn)
            assert _saved_options(conn) != before
            raise RuntimeError("stopped")

        with monkeypatch.context() as patched:
            patched.setitem(MIGRATIONS, 232, fails)
            with pytest.raises(MigrationError, match="stopped"):
                migrate_to_current(db, 233)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 232
        assert _saved_options(db) == before
        assert _setting(db) == ('{"session_id": "abc"}', "t")

        # Backups are named to the second, and both attempts can fall in the same one here.
        for backup in pre_migration_backups(tmp_path / "corsia.db"):
            backup.unlink()
        assert migrate_to_current(db, 233).migrated
        after = _saved_options(db)
        for kind, options in OPTIONS.items():
            for state in STATES:
                assert json.loads(after[f"{kind}-{state}"]) == _renamed(options)
        assert _setting(db) == ('{"thread_id": "abc"}', "t")


def test_inputs_are_found_by_their_index_and_the_search_index_is_left_alone():
    with closing(_database_before()) as db:
        plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + step._RENAME_OPTION)]
        assert any("idx_messages_input_order" in line for line in plan), plan
        search = [tuple(row) for row in db.execute("SELECT id,block FROM messages_fts_data ORDER BY id")]
        assert search
        step.migrate_232_to_233(db)
        db.commit()  # FTS5 writes its index only here.
        assert [tuple(row) for row in db.execute("SELECT id,block FROM messages_fts_data ORDER BY id")] == search


def test_no_step_reads_the_setting_through_the_live_reader(monkeypatch):
    """The live reader refuses the old key, so an earlier step that used it would fail the upgrade."""
    with closing(v041_database()) as db:
        _set_agent(db, json.dumps({"session_id": _thread(db)}))

        def read(*_args, **_kwargs):
            raise AssertionError("an upgrade step called the live setting reader")

        patched = 0
        for module in (corsia_agent, conductor, lesson_report_sources):
            for name in ("corsia_agent_thread_id", "get_corsia_agent", "is_corsia_agent", "set_corsia_agent"):
                if hasattr(module, name):
                    monkeypatch.setattr(module, name, read)
                    patched += 1
        assert patched >= 4
        assert migrate_to_current(db, 233).from_version == 166


def test_a_database_without_the_tables_is_left_alone():
    with closing(sqlite3.connect(":memory:")) as db:
        step.migrate_232_to_233(db)
        assert db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
