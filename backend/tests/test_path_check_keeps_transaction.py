"""Checking a path reads the repository policies on the thread's shared connection.

A caller that checks a path inside its own write keeps that write: what it wrote
stays, and nobody else can write until it is done.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tests.test_checkpoint_placement import _raw
from tests.test_lesson_gate_place import FIELDS, THREAD, _entry, _place, _state, env  # noqa: F401
from tests.test_lesson_placement import _answer


def _resolve(path: Path, for_write: bool) -> None:
    from tools.filesystem_gate import resolve_path

    resolve_path(str(path), for_write=for_write)


def _allowed(path: Path, for_write: bool) -> None:
    from tools.sandbox_config import is_path_allowed

    is_path_allowed(path, for_write=for_write)


def _repository(path: Path, for_write: bool) -> None:
    from tools.sandbox_config import check_repo_write_path

    check_repo_write_path(path)


@pytest.mark.parametrize("for_write", [False, True], ids=["read", "write"])
@pytest.mark.parametrize("check", [_resolve, _allowed, _repository])
def test_a_path_check_keeps_the_write_it_runs_in(isolated_db, tmp_path, monkeypatch, check, for_write):
    from infra.database import get_db, write_transaction

    monkeypatch.setattr("tools.sandbox_config._STATIC_ALLOWED_RW", [tmp_path.resolve()])
    db = get_db()
    with write_transaction(db, scope="path_check") as connection:
        connection.execute("INSERT INTO settings(key,value,updated_at) VALUES ('kept','1','t')")
        check(tmp_path / "note.md", for_write)
        assert connection.in_transaction

    assert db.execute("SELECT value FROM settings WHERE key='kept'").fetchone()["value"] == "1"


def _linked_context(env) -> dict:  # noqa: F811
    away = env.workspace / "shared" / "lane-context"
    away.mkdir(parents=True)
    env.tray.mkdir(parents=True, exist_ok=True)
    (env.tray / "context").symlink_to(away)
    return {"verdict": "written", "placement": _raw(q1="agent")}


def _trial_for_a_context_file(env) -> dict:  # noqa: F811
    rule = env.workspace / "context" / "rule.md"
    rule.parent.mkdir(parents=True, exist_ok=True)
    rule.write_text("# Rule\n", encoding="utf-8")
    return {"verdict": "trial", "placement": _answer(target_file="context/rule.md", target_section="Lessons")}


@pytest.mark.parametrize("destination", [_linked_context, _trial_for_a_context_file])
def test_placing_a_lesson_checks_and_queues_it_in_one_locked_step(env, monkeypatch, destination):  # noqa: F811
    from infra import database, placement_marks

    monkeypatch.setattr("tools.continuity.get_db", database.get_db)  # shared with the check, as on a server
    monkeypatch.setattr("tools.sandbox_config._STATIC_ALLOWED_RW", [env.workspace.resolve()])
    path = env.db.execute("PRAGMA database_list").fetchone()[2]
    real, locked = placement_marks.set_mark, []

    def set_mark(db, **mark):
        other = sqlite3.connect(path, timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")
            locked.append(False)
        except sqlite3.OperationalError:
            locked.append(True)
        finally:
            other.close()
        return real(db, **mark)

    monkeypatch.setattr(placement_marks, "set_mark", set_mark)
    entry = _entry(env, refs=[{"kind": "turn", "reference": "turn-7"}])

    reply = _place(env, entry, **{**FIELDS, **destination(env)})

    assert locked == [True], reply
    assert _state(env, entry) == ("active", "selected")
