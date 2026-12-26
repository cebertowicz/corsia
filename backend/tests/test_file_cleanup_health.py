"""What a night says about entries it holds or can't remove, in its note and in its health record.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

from datetime import time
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
    AGENT, DAY, SOON, STARTED, WHEN, agent, at, db, holding_folders, just_before, make_file, make_folder, newest, removals,
    workspace,
)
from tests.registry_helpers import make_thread
from tests.test_file_cleanup_names import break_notes
from tests.test_file_cleanup_night import local, state, thread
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


def test_the_record_counts_what_is_due_and_stays_for_the_repository_in_it(db, agent):  # noqa: F811
    clone = make_folder(agent / "working" / "clone")
    (clone / ".git").mkdir()
    make_file(agent / "working" / "unkept.md")

    run.run_once(db, local(STARTED + 6 * DAY))
    assert records(db)[-1]["repository_held"] == 0  # Not due by age yet.
    run.run_once(db, local(SOON))

    assert records(db)[-1]["repository_held"] == 1 and records(db)[-1]["removed"] == 1
    assert (clone / "sub" / "result.txt").exists()


def test_the_record_says_what_the_night_before_warned_of_and_what_was_kept_since(
        db, workspace, agent, owner):  # noqa: F811
    thread(db)
    work = agent / "working"
    for name in ("dropped.md", "kept.md"):
        make_file(work / name)
    for name in ("folder-dropped", "folder-kept"):
        make_folder(work / name)
    kept_before = make_file(work / "kept-before.md")
    listed = local(newest(kept_before) + 6 * DAY, time(18))
    write_keep(kept_before, kind="agent", by_id=AGENT, source="manual", db=db, at=(listed - DAY).isoformat())
    db.commit()
    run.run_once(db, listed)
    first = records(db)[-1]
    for path in (work / "kept.md", work / "folder-kept" / "inside.txt"):  # A Keep inside a folder keeps the folder.
        write_keep(path, kind="agent", by_id=AGENT, source="manual", db=db, at=(listed + DAY / 4).isoformat())
    db.commit()

    run.run_once(db, listed + DAY)

    assert (first["warned"], first["warned_kept"]) == (0, 0)
    assert (records(db)[-1]["warned"], records(db)[-1]["warned_kept"]) == (4, 2)


def test_a_keep_on_the_folder_above_counts_for_all_in_it(db, workspace, agent, owner):  # noqa: F811
    thread(db)
    paths = [make_file(agent / "scratch" / name) for name in ("one.md", "two.md")]
    listed = local(newest(paths[1]) + 6 * DAY, time(18))
    run.run_once(db, listed)
    write_keep(agent / "scratch", kind="agent", by_id=AGENT, source="manual", db=db, at=(listed + DAY / 4).isoformat())
    db.commit()
    run.run_once(db, listed + DAY)
    assert (records(db)[-1]["warned"], records(db)[-1]["warned_kept"]) == (2, 2)


def test_entries_nobody_was_warned_of_are_counted_apart_from_the_warned(db, workspace, agent):  # noqa: F811
    """There is no row for this agent and no agent of CORSIA's to tell instead."""
    path = make_file(agent / "working" / "draft.md")
    listed = local(newest(path) + 5 * DAY, time(23, 59))  # This night and the next list it, at any time of day.
    run.run_once(db, listed)
    run.run_once(db, listed + DAY)
    assert state(db, listed)[1]["leaving"] == {}
    assert [(record["warned"], record["unwarned"]) for record in records(db)] == [(0, 1), (0, 1)]

    thread(db)
    run.run_once(db, listed + 2 * DAY)
    assert records(db)[-1]["unwarned"] == 0


def test_an_attempt_without_notes_records_the_last_known_count_of_the_unwarned(
        db, workspace, agent, monkeypatch):  # noqa: F811
    path = make_file(agent / "working" / "draft.md")
    listed = local(newest(path) + 5 * DAY, time(23, 59))  # This night and the next list it, at any time of day.
    with monkeypatch.context() as patch:
        patch.setattr(run, "undeclared_top_entries", lambda _db: (_ for _ in ()).throw(OSError("unreadable")))
        run.run_once(db, listed)  # Cut short before its notes were sorted.
    break_notes(monkeypatch, times=1)
    run.run_once(db, listed)  # Sorted, but its notes could not be written.
    run.run_once(db, listed + DAY)

    assert [(record["result"], record["unwarned"]) for record in records(db)] == [
        ("failed", 0), ("failed", 1), ("ok", 1)]


@pytest.mark.parametrize("attempts", [2])
def test_a_second_attempt_does_not_count_the_same_things_twice(db, agent, monkeypatch, attempts):  # noqa: F811
    register_script(db, make_thread(db), make_file(agent / "scratch" / "tool" / "run.py"))
    make_folder(agent / "working" / ".corsia-removing-notes")
    monkeypatch.setattr(run, "undeclared_top_entries", lambda _db: (_ for _ in ()).throw(OSError("unreadable")))
    for _attempt in range(attempts):
        run.run_once(db, local(WHEN))
    assert [(record["lookalikes"], record["script_held"]) for record in records(db)] == [(1, 1)] * attempts
