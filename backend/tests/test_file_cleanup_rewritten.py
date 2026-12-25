"""Cleanup notes nobody has been given yet, written again when what their reader may be told changes."""

from datetime import time
import sqlite3

import pytest

from api.thread_mutations import _write_metadata_patch
from core.file_cleanup_notes import rewrite_unread_notes
from core.file_cleanup_state import load_state
from llm import locality
from llm.locality import set_project_cloud_models_off
from prompts.file_cleanup_text import quoted
from tests.file_cleanup_helpers import AGENT, DAY, WHEN, agent, db, make_file, newest, workspace  # noqa: F401
from tests.test_file_cleanup_names import HELD, LEAVING, UNKNOWN, local_only, projects  # noqa: F401
from tests.test_file_cleanup_night import local, thread
from tests.test_file_cleanup_notes import OWNER, consume, notes, owner, refuse, settle_night  # noqa: F401


def in_project(db, agent, project):
    db.execute("UPDATE threads SET project_id=? WHERE id=?", (project, agent))
    db.commit()


def due_soon(path):
    return local(newest(path) + 6 * DAY, time(18))


def test_a_project_set_to_local_only_leaves_only_counts_in_every_waiting_note(db, projects, owner, monkeypatch):
    """Notes to two agents outside the project, and one to its own agent."""
    local_only(db, "id-secret", False)
    for name, project in ((AGENT, "id-secret"), ("done", "id-secret"), ("above", "id-plain")):
        thread(db, name)
        in_project(db, name, project)
    db.execute("UPDATE threads SET agent_status='finished' WHERE id='done'")
    db.commit()
    own = make_file(projects / "secret" / ".threads" / AGENT / "working" / "payroll.txt")
    finished = make_file(projects / "secret" / ".threads" / "done" / "working" / "merger.txt")
    stuck = make_file(projects / "secret" / "working" / "ledger.txt")
    ordinary = make_file(projects / "plain" / "working" / "ordinary.txt")
    for path in (stuck, ordinary):
        refuse(path, monkeypatch)
    now = due_soon(own)
    settle_night(db, now)
    settle_night(db, now + 2 * DAY)
    [before] = [note for note in notes(db, OWNER, LEAVING) if finished.name in note][-1:]
    reports = notes(db)
    assert quoted(str(stuck)) in " ".join(reports) and quoted(str(finished)) in before

    set_project_cloud_models_off("id-secret", cloud_models_off=True, db=db)

    after = [*notes(db), *notes(db, OWNER, LEAVING)]
    assert len(notes(db)) == len(reports)
    assert not any(name in note for note in after for name in (own.name, finished.name, stuck.name))
    assert any(f"It could not remove 1 entry, {HELD.format(1)}." in note for note in notes(db))
    assert any(f"due to leave within 2 days, {HELD.format(1)}." in note for note in notes(db, OWNER, LEAVING))
    assert sum(quoted(str(ordinary)) in note for note in notes(db)) == 1  # Still told, and still told once.
    assert any(quoted(str(own)) in note for note in notes(db, AGENT, LEAVING))  # The project's own agent.
    digest = consume(db)
    assert "ordinary.txt" in digest and not any(name in digest for name in (finished.name, stuck.name))


@pytest.mark.parametrize("to", ["id-plain", None])
def test_an_agent_that_leaves_a_local_only_project_is_given_counts(db, projects, owner, to):
    thread(db)
    in_project(db, AGENT, "id-secret")
    path = make_file(projects / "secret" / ".threads" / AGENT / "working" / "payroll.txt")
    settle_night(db, due_soon(path))
    [note] = notes(db, AGENT, LEAVING)
    assert quoted(str(path)) in note
    user = db.execute("SELECT user_id FROM threads WHERE id=?", (AGENT,)).fetchone()[0]
    assert _write_metadata_patch(AGENT, user, {"project_id": to}, WHEN.isoformat())["status"] == "ok"
    [note] = notes(db, AGENT, LEAVING)
    assert f"1 of your files or folders was due to leave within 2 days, {HELD.format(1)}." in note
    assert path.name not in note and path.name not in consume(db, AGENT)


@pytest.mark.asyncio
async def test_moving_an_agent_with_the_project_tool_gives_it_counts_too(db, projects, owner, monkeypatch):
    from tools.query_projects import SetConversationProjectTool

    async def no_boundary(*_args, **_kwargs):
        return None

    monkeypatch.setattr("thread.runtime_boundary.post_context_boundary_effects", no_boundary)
    thread(db)
    in_project(db, AGENT, "id-secret")
    path = make_file(projects / "secret" / ".threads" / AGENT / "working" / "payroll.txt")
    settle_night(db, due_soon(path))
    assert path.name in notes(db, AGENT, LEAVING)[0]
    await SetConversationProjectTool().execute(AGENT, "id-plain")
    assert db.execute("SELECT project_id FROM threads WHERE id=?", (AGENT,)).fetchone()[0] == "id-plain"
    [note] = notes(db, AGENT, LEAVING)
    assert HELD.format(1) in note and path.name not in note


def test_an_agent_that_leaves_an_ordinary_project_keeps_its_note(db, projects, owner):
    thread(db)
    in_project(db, AGENT, "id-plain")
    path = make_file(projects / "plain" / ".threads" / AGENT / "working" / "ordinary.txt")
    settle_night(db, due_soon(path))
    before = db.execute("SELECT seq,summary FROM context_change_journal WHERE object_id=?", (AGENT,)).fetchall()
    user = db.execute("SELECT user_id FROM threads WHERE id=?", (AGENT,)).fetchone()[0]
    assert _write_metadata_patch(AGENT, user, {"project_id": None}, WHEN.isoformat())["status"] == "ok"
    after = db.execute("SELECT seq,summary FROM context_change_journal WHERE object_id=?", (AGENT,)).fetchall()
    assert before and [tuple(row) for row in before] == [tuple(row) for row in after]


def test_a_note_that_cannot_be_sorted_again_is_reduced_to_counts(db, projects, owner, monkeypatch):
    thread(db)
    in_project(db, AGENT, "id-plain")
    path = make_file(projects / "plain" / ".threads" / AGENT / "working" / "ordinary.txt")
    settle_night(db, due_soon(path))

    def unreadable(*, db):
        raise sqlite3.OperationalError("private")

    monkeypatch.setattr(locality, "cloud_off_project_ids", unreadable)
    set_project_cloud_models_off("id-secret", cloud_models_off=True, db=db)
    [note] = notes(db, AGENT, LEAVING)
    assert f"1 of your files or folders was due to leave within 2 days, {UNKNOWN}." in note
    assert path.name not in note and "keep_file" in note


def test_only_waiting_notes_are_written_again_and_other_journal_rows_stay(db, projects, workspace, owner):
    stray = make_file(workspace / "stray.txt")
    settle_night(db, local(WHEN))
    assert quoted(stray.name) in consume(db)
    db.execute("INSERT INTO context_change_journal(object_kind,object_id,change_kind,summary,details_json,created_at) "
               "VALUES ('thread_context',?,'updated','other','not json','t')", (OWNER,))
    db.commit()
    rows = "SELECT seq,summary FROM context_change_journal ORDER BY seq"
    before = [tuple(row) for row in db.execute(rows)]
    set_project_cloud_models_off("id-secret", cloud_models_off=True, db=db)
    assert [tuple(row) for row in db.execute(rows)] == before


def test_a_report_written_again_tells_only_what_its_own_night_found(db, projects, workspace, owner):
    first = make_file(workspace / "first.txt")
    settle_night(db, local(WHEN))
    second = make_file(workspace / "second.txt")
    settle_night(db, local(WHEN) + DAY)
    earlier, later = notes(db)
    assert quoted(first.name) in earlier and quoted(second.name) in later
    rewrite_unread_notes(db)
    db.commit()
    assert notes(db) == [earlier, later]
    told = load_state(db)["problems"]["undeclared"]
    assert told[first.name]["note_seq"] < told[second.name]["note_seq"]


def test_a_failed_change_leaves_the_waiting_notes_as_they_were(db, projects, owner, monkeypatch):
    local_only(db, "id-secret", False)
    thread(db)
    in_project(db, AGENT, "id-plain")
    path = make_file(projects / "plain" / ".threads" / AGENT / "working" / "ordinary.txt")
    settle_night(db, due_soon(path))
    before = notes(db, AGENT, LEAVING)
    monkeypatch.setattr("core.file_cleanup_notes.append_thread_context_note",
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(sqlite3.OperationalError("full")))
    with pytest.raises(sqlite3.OperationalError):
        set_project_cloud_models_off("id-secret", cloud_models_off=True, db=db)
    assert before and notes(db, AGENT, LEAVING) == before
    assert not locality.cloud_off_project_ids(db=db)
