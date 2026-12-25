"""A path opened after the cleanup removed it: recorded once, and never felt by the reader.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import threading
from time import monotonic
from typing import Any

from fastapi import HTTPException
import pytest

from api import files_history, files_load
from infra import database
from registry import removal_needed
from registry.keep_removals import record_removal
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, DAY, STARTED, agent, db, make_file, make_folder, workspace,
)
from tools import sandbox_config
from tools.filesystem_edit import EditFileTool, ListDirTool, MultiEditTool
from tools.filesystem_rw import ReadFileTool

CHANGE = {"old_string": "a", "new_string": "b"}
AGENT_CALLS: dict[str, tuple[Any, dict[str, Any], str]] = {
    "read_file": (ReadFileTool, {}, "Error: File not found: {}"),
    "edit_file": (EditFileTool, CHANGE, "Error: File not found: {}"),
    "multi_edit": (MultiEditTool, {"edits": [CHANGE]}, "Error: File not found: {}"),
    "list_dir": (ListDirTool, {}, "Error: Directory not found: {}"),
}
PERSON_OPENS = {
    "a document": lambda path: files_load.read_document(path, "user-1", None, None),
    "an image": lambda path: files_load.read_image_file(path, None),
    "its history": lambda path: files_history.history(path, "user-1", None, None),
}


def settled() -> None:
    """Wait for the looks handed over so far."""
    removal_needed._worker.submit(lambda: None).result(timeout=30)


def needed(db) -> list[dict]:  # noqa: F811
    settled()
    return [json.loads(row[0]) for row in db.execute(
        "SELECT attributes FROM outcome_events WHERE event_name='document.file_cleanup.needed' ORDER BY rowid")]


def removed(db, path: Path, *, is_folder: bool = False, days: float = 3) -> int:  # noqa: F811
    return record_removal(path, owner_thread_id=AGENT, is_folder=is_folder, db=db, now=STARTED - days * DAY)


@pytest.fixture(autouse=True)
def reachable(workspace, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [workspace])
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RO", [])
    monkeypatch.setattr(sandbox_config, "_list_authoritative_repo_policies", lambda **_: [])


async def call(name: str, path: Path, root: Path) -> str:
    tool, arguments, _answer = AGENT_CALLS[name]
    return await tool(workspace=root, allowed_dir=root).execute(str(path), **arguments)


def person_opens(what: str, path: Path) -> None:
    with pytest.raises(HTTPException) as refused:
        PERSON_OPENS[what](str(path))
    assert (refused.value.status_code, refused.value.detail) == (404, "No such file")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", AGENT_CALLS)
async def test_an_agent_that_finds_nothing_is_recorded_once_and_answered_as_before(db, workspace, agent, name):  # noqa: F811
    path = agent / "working" / "draft"
    removal = removed(db, path)

    answers = [await call(name, path, workspace) for _again in range(2)]

    assert answers == [AGENT_CALLS[name][2].format(path)] * 2
    (event,) = needed(db)
    assert event == {"removal_id": str(removal), "by": "agent", "days_since": pytest.approx(3, abs=0.1)}
    assert db.execute("SELECT COUNT(*) FROM outcome_event_counters WHERE event_name=?",
                      (removal_needed.NEEDED,)).fetchone()[0] == 0  # Read first, so nothing was written twice.


@pytest.mark.parametrize("what", PERSON_OPENS)
def test_a_person_who_finds_nothing_is_recorded_once_and_answered_as_before(db, agent, what):  # noqa: F811
    path = agent / "scratch" / "chart.png"
    removal = removed(db, path)

    for _again in range(2):
        person_opens(what, path)

    assert [(event["removal_id"], event["by"]) for event in needed(db)] == [(str(removal), "person")]


@pytest.mark.asyncio
async def test_a_person_and_an_agent_each_count_once_for_one_removal(db, workspace, agent):  # noqa: F811
    folder = agent / "working" / "report"
    removal = removed(db, folder, is_folder=True)

    person_opens("a document", folder / "sub" / "result.md")
    person_opens("an image", folder / "chart.png")
    await call("read_file", folder / "sub" / "result.md", workspace)
    await call("list_dir", folder / "sub", workspace)

    events = needed(db)
    assert sorted(event["by"] for event in events) == ["agent", "person"]
    assert {event["removal_id"] for event in events} == {str(removal)}
    stored = str([tuple(row) for row in db.execute(
        "SELECT * FROM outcome_events WHERE event_name=?", (removal_needed.NEEDED,))])
    assert not any(name in stored for name in ("report", "result", "chart", ".threads"))


def test_the_newest_removal_of_a_name_is_the_one_needed_and_each_counts(db, agent):  # noqa: F811
    path = agent / "working" / "draft.md"
    first = removed(db, path, days=9)
    person_opens("a document", path)
    settled()
    second = removed(db, path, days=1)
    person_opens("a document", path)

    assert [event["removal_id"] for event in needed(db)] == [str(first), str(second)]


def test_an_id_given_again_after_its_record_expired_is_another_removal(db, agent):  # noqa: F811
    path = agent / "working" / "draft.md"
    first = removed(db, path, days=9)
    person_opens("a document", path)
    settled()
    db.execute("DELETE FROM file_removals")
    db.commit()

    assert removed(db, path, days=1) == first
    person_opens("a document", path)

    assert len(needed(db)) == 2


@pytest.mark.parametrize(("removed_name", "opened_name"), [
    ("Draft.md", "draft.md"), ("caf\u00e9.md", "cafe\u0301.md"), ("cafe\u0301.md", "caf\u00e9.md"),
])
def test_another_spelling_of_a_removed_name_counts(db, agent, removed_name, opened_name):  # noqa: F811
    removal = removed(db, agent / "working" / removed_name)
    person_opens("a document", agent / "working" / opened_name)
    assert [event["removal_id"] for event in needed(db)] == [str(removal)]


def test_a_path_through_a_link_counts(db, workspace, agent):  # noqa: F811
    removal = removed(db, agent / "working" / "draft.md")
    (workspace / "alias").symlink_to(agent, target_is_directory=True)
    person_opens("a document", workspace / "alias" / "working" / "draft.md")
    assert [event["removal_id"] for event in needed(db)] == [str(removal)]


@pytest.mark.asyncio
async def test_what_cleanup_did_not_remove_records_nothing(db, workspace, agent):  # noqa: F811
    removed(db, agent / "working" / "draft")
    beside = agent / "working" / "draft-2"
    person_opens("a document", beside)
    await call("read_file", beside, workspace)
    person_opens("a document", workspace / "shared" / "draft")
    assert needed(db) == []


@pytest.mark.asyncio
async def test_a_removed_name_that_is_there_again_records_nothing(db, workspace, agent):  # noqa: F811
    path = make_file(agent / "working" / "draft.md", "new work")
    removed(db, path)
    assert "new work" in await call("read_file", path, workspace)
    removal_needed.opened_missing(path, "agent")  # Made again between the open and the look.
    assert needed(db) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", AGENT_CALLS)
async def test_an_agent_refused_for_scope_records_nothing(db, workspace, agent, name, tmp_path):  # noqa: F811
    outside = tmp_path / "elsewhere" / ".threads" / "other" / "working" / "draft.md"
    removed(db, outside)
    answer = await call(name, outside, workspace)
    assert answer.startswith("Error") and "not found" not in answer
    assert needed(db) == []


@pytest.mark.asyncio
async def test_a_file_hidden_from_the_reader_records_nothing(db, workspace, agent, monkeypatch):  # noqa: F811
    from tools import filesystem_gate

    path = agent / "working" / "draft.md"
    removed(db, path)
    monkeypatch.setattr(filesystem_gate, "carry_in_hides", lambda *_args, **_kwargs: True)
    assert await call("read_file", path, workspace) == f"Error: File not found: {path}"
    assert needed(db) == []


# --- it is never felt ---------------------------------------------------------


@pytest.mark.asyncio
async def test_a_slow_or_locked_database_does_not_hold_up_the_reader(db, workspace, agent):  # noqa: F811
    path = agent / "working" / "draft.md"
    removed(db, path)
    release = threading.Event()
    removal_needed._worker.submit(release.wait, 30)
    try:
        started = monotonic()
        for _many in range(200):
            assert await call("read_file", path, workspace) == f"Error: File not found: {path}"
        assert monotonic() - started < 20
        assert removal_needed._worker._work_queue.qsize() <= removal_needed._WAITING
    finally:
        release.set()
    assert len(needed(db)) == 1
    # Every place was given back, so later looks are not dropped.
    assert [removal_needed._room.acquire(blocking=False) for _place in range(removal_needed._WAITING)] == (
        [True] * removal_needed._WAITING)
    for _place in range(removal_needed._WAITING):
        removal_needed._room.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["the look", "the record", "the hand-over"])
async def test_a_failure_changes_no_answer(db, workspace, agent, monkeypatch, broken):  # noqa: F811
    path = agent / "working" / "draft.md"
    removed(db, path)

    def fail(*_args, **_kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    closed = type("Closed", (), {"submit": staticmethod(fail)})()
    name, instead = {"the look": ("surely_gone", fail), "the record": ("record_outcome_event", fail),
                     "the hand-over": ("_worker", closed)}[broken]
    worker = removal_needed._worker
    with monkeypatch.context() as patch:
        patch.setattr(removal_needed, name, instead)
        assert await call("read_file", path, workspace) == f"Error: File not found: {path}"
        person_opens("a document", path)
        worker.submit(lambda: None).result(timeout=30)
    assert needed(db) == []


def test_a_look_never_reaches_a_database_chosen_later(db, agent, monkeypatch, tmp_path):  # noqa: F811
    path = agent / "working" / "draft.md"
    removed(db, path)
    release = threading.Event()
    removal_needed._worker.submit(release.wait, 30)
    removal_needed.opened_missing(path, "person")
    later = tmp_path / "later.db"
    with monkeypatch.context() as patch:
        patch.setattr(database, "DB_PATH", later)
        release.set()
        settled()
    assert not later.exists() and len(needed(db)) == 1


def test_a_path_outside_any_work_area_is_never_looked_up(db, workspace, monkeypatch):  # noqa: F811
    looks: list[tuple] = []
    monkeypatch.setattr(removal_needed, "_look", lambda *args: looks.append(args))
    person_opens("a document", workspace / "shared" / "page.md")
    settled()
    assert looks == []
