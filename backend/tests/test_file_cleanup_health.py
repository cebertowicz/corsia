"""What a night says about entries it holds or can't remove, in its note and in its health record.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from core import file_cleanup as cleanup, file_cleanup_remove as remover
from core.file_cleanup_state import load_state
from jobs import file_cleanup_run as run
from prompts.file_cleanup_text import quoted
from registry.holding import holding_name
from registry.keep_store import write_keep
from tests.cleanup_script_helpers import register_script
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, DAY, SOON, STARTED, WHEN, agent, at, db, holding_folders, just_before, make_file, make_folder, removals,
    workspace,
)
from tests.registry_helpers import make_thread
from tests.test_file_cleanup_night import local, state
from tests.test_file_cleanup_notes import notes, owner  # noqa: F401  (fixture)


def records(db) -> list[dict]:  # noqa: F811
    return [json.loads(row[0]) for row in db.execute(
        "SELECT attributes FROM outcome_events WHERE event_name='document.file_cleanup.attempted' ORDER BY rowid")]


def test_a_held_file_whose_name_was_taken_is_named_where_it_is_held(db, workspace, agent, owner):  # noqa: F811
    area = agent / "working"
    held = make_file(area / holding_name(STARTED) / ".DS_Store", "old")
    new = make_file(area / ".DS_Store", "new")
    write_keep(new, kind="agent", by_id=AGENT, source="manual", db=db, at=SOON.isoformat())
    db.commit()

    run.run_once(db, local(SOON))

    assert quoted(str(held)) in notes(db)[-1] and quoted(str(new)) not in notes(db)[-1]
    assert held.read_text() == "old" and new.read_text() == "new"
    assert records(db)[-1]["held"] == records(db)[-1]["stuck"] == 1

    new.unlink()
    run.run_once(db, local(SOON + DAY))
    assert load_state(db)["problems"]["stuck"] == {} and holding_folders(workspace) == []


def test_a_failed_record_whose_name_was_taken_does_not_name_the_new_file(db, agent, at, monkeypatch):  # noqa: F811
    entry = make_file(agent / "working" / "draft.md", "old")

    def fail(*_args, **_kwargs):
        make_file(entry, "new")
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(remover, "record_removal", fail)

    report = cleanup.run_cleanup(db, now=SOON)

    (holding,) = holding_folders(agent)
    assert report.held == [holding / entry.name] and report.refused == [] and entry.read_text() == "new"


def test_a_retry_that_finishes_what_was_held_does_not_report_it_as_stuck(
        db, workspace, agent, owner, monkeypatch):  # noqa: F811
    entry = make_folder(agent / "working" / "draft")
    (entry / "sub").chmod(0o555)
    just_before(monkeypatch, remover, "_delete", lambda: make_file(entry, "new"))
    now = local(WHEN)
    with monkeypatch.context() as patch:
        patch.setattr(run, "undeclared_top_entries", lambda _db: (_ for _ in ()).throw(OSError("unreadable")))
        run.run_once(db, now)
    (holding,) = holding_folders(workspace)
    status, result = state(db, now)
    assert status == "error" and result["stuck"] == [str(holding / entry.name)]
    (holding / entry.name / "sub").chmod(0o755)
    write_keep(entry, kind="agent", by_id=AGENT, source="manual", db=db, at=now.isoformat())
    db.commit()

    run.run_once(db, now)

    status, result = state(db, now)
    assert status == "ok" and result["stuck"] == [] and holding_folders(workspace) == []
    assert not any("could not remove" in note for note in notes(db))


def test_a_folder_only_named_like_a_holding_folder_is_counted_and_not_told(db, workspace, agent, owner):  # noqa: F811
    odd = make_folder(agent / "working" / ".corsia-removing-notes")

    run.run_once(db, local(WHEN))

    assert odd.exists() and state(db, WHEN)[1]["stuck"] == [] and notes(db) == []
    (record,) = records(db)
    assert (record["lookalikes"], record["held"], record["stuck"]) == (1, 0, 0)


def test_the_record_says_how_often_the_registry_was_read_again(db, agent, at):  # noqa: F811
    for name in ("one.md", "two.md"):
        make_file(agent / "working" / name)
    elsewhere = make_file(agent / "scratch" / "kept.md")
    at("as the lock is taken", lambda: write_keep(
        elsewhere, kind="agent", by_id=AGENT, source="manual", db=db, at=SOON.isoformat()))

    run.run_once(db, local(SOON))

    assert len(removals(db)) == 2 and records(db)[-1]["record_passes"] == 2


def test_the_record_counts_what_is_due_and_stays_only_for_a_registered_script(db, workspace, agent):  # noqa: F811
    tool = agent / "scratch" / "tool"
    register_script(db, make_thread(db), make_file(tool / "run.py"))
    kept_too = agent / "working" / "kept"
    register_script(db, make_thread(db), make_file(kept_too / "run.py"))
    write_keep(kept_too, kind="agent", by_id=AGENT, source="manual", db=db, at=SOON.isoformat())
    make_file(agent / "working" / "unkept.md")
    db.commit()

    run.run_once(db, local(STARTED + 6 * DAY))
    assert records(db)[-1]["script_held"] == 0  # Not due by age yet.
    run.run_once(db, local(SOON))

    assert records(db)[-1]["script_held"] == 1 and records(db)[-1]["removed"] == 1
    assert tool.exists() and kept_too.exists()


@pytest.mark.parametrize("attempts", [2])
def test_a_second_attempt_does_not_count_the_same_things_twice(db, agent, monkeypatch, attempts):  # noqa: F811
    register_script(db, make_thread(db), make_file(agent / "scratch" / "tool" / "run.py"))
    make_folder(agent / "working" / ".corsia-removing-notes")
    monkeypatch.setattr(run, "undeclared_top_entries", lambda _db: (_ for _ in ()).throw(OSError("unreadable")))
    for _attempt in range(attempts):
        run.run_once(db, local(WHEN))
    assert [(record["lookalikes"], record["script_held"]) for record in records(db)] == [(1, 1)] * attempts
