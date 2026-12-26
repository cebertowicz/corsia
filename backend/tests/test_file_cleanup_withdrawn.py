"""Cleanup notes nobody has been given yet, withdrawn when what their reader may be told changes."""

from datetime import time
import sqlite3

import pytest

from api.thread_mutations import _write_metadata_patch
from core.file_cleanup_notes import withdraw_unread_notes
from core.file_cleanup_state import load_state
from infra.conductor import set_project_conductor
from infra.corsia_agent import set_corsia_agent
from infra.database import write_transaction
from infra.queued_input_settlement import cancel_queued
from jobs import file_cleanup_run as run
from llm import locality
from llm.locality import set_project_cloud_models_off
from prompts.file_cleanup_text import quoted
from tests.file_cleanup_helpers import (  # noqa: F401
    AGENT, DAY, WHEN, agent, db, just_before, make_file, newest, real_listings, workspace,
)
from tests.test_file_cleanup_names import HELD, LEAVING, local_only, projects  # noqa: F401
from tests.test_file_cleanup_night import local, thread
from tests.test_file_cleanup_notes import OWNER, consume, notes, owner, refuse, settle_night  # noqa: F401

SUCCESSOR = "next-owner"
CONDUCTOR = "conductor"
UNTOLD = "It left 1 entry in place that was due to leave, because it found no agent to warn."
pytestmark = pytest.mark.usefixtures("real_listings")


def in_project(db, agent, project):
    db.execute("UPDATE threads SET project_id=? WHERE id=?", (project, agent))
    db.commit()


def due_soon(path):
    """The first of the two nights before this file leaves."""
    return local(newest(path) + 5 * DAY, time(23, 59))


def switch(db):
    set_project_cloud_models_off("id-secret", cloud_models_off=True, db=db)


def move(db, to="id-plain"):
    user = db.execute("SELECT user_id FROM threads WHERE id=?", (AGENT,)).fetchone()[0]
    assert _write_metadata_patch(AGENT, user, {"project_id": to}, WHEN.isoformat())["status"] == "ok"


def finish(db, agent):
    """An agent with nobody above it finishes: the CORSIA agent is warned instead, where it may open the folder."""
    db.execute("UPDATE threads SET agent_status='finished' WHERE id=?", (agent,))
    db.commit()


def appoint(db):
    """Give the project "secret" a conductor, which may open the folders in it whatever its setting."""
    thread(db, CONDUCTOR)
    in_project(db, CONDUCTOR, "id-secret")
    assert set_project_conductor("id-secret", CONDUCTOR, db=db)


def rows(db):
    return [tuple(row) for row in db.execute("SELECT * FROM context_change_journal ORDER BY seq")]


@pytest.fixture
def warned(db, projects, owner):
    """Warn of a file in the project "secret": its maker, inside the project, or else the CORSIA agent."""
    def warn(*, maker):
        thread(db)
        local_only(db, "id-secret", maker)
        in_project(db, AGENT, "id-secret")
        if not maker:
            finish(db, AGENT)
        path = make_file(projects / "secret" / ".threads" / AGENT / "working" / "payroll.txt")
        now, reader = due_soon(path), AGENT if maker else OWNER
        settle_night(db, now)
        [note] = notes(db, reader, LEAVING)
        assert quoted(str(path)) in note
        return path, now, reader
    return warn


async def move_by_tool(db, monkeypatch):
    """The CORSIA agent may move a chat out of a Local only project only while its own chat is Local only."""
    from tools.conversation_project import SetConversationProjectTool

    async def no_boundary(*_args, **_kwargs):
        return None

    monkeypatch.setattr("thread.runtime_boundary.post_context_boundary_effects", no_boundary)
    db.execute("UPDATE threads SET local_only=1 WHERE id=?", (OWNER,))
    db.commit()
    await SetConversationProjectTool().execute(AGENT, "id-plain", _thread_id=OWNER)
    db.execute("UPDATE threads SET local_only=0 WHERE id=?", (OWNER,))  # It may not open the project's files again.
    db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["setting", "edit", "edit to no project", "tool"])
async def test_a_change_withdraws_the_waiting_warning_and_the_file_waits_for_a_new_one(db, warned, monkeypatch, how):
    path, now, reader = warned(maker=how != "setting")
    if how == "setting":
        switch(db)
    elif how == "tool":
        await move_by_tool(db, monkeypatch)
    else:
        move(db, None if how == "edit to no project" else "id-plain")
    project = db.execute("SELECT project_id FROM threads WHERE id=?", (AGENT,)).fetchone()[0]
    assert project == {"setting": "id-secret", "edit to no project": None}.get(how, "id-plain")
    assert not notes(db, reader, LEAVING) and path.name not in (consume(db, reader) or "")

    for night in (1, 2, 3):  # Past its date, and no agent may open it.
        settle_night(db, now + night * DAY)
        assert path.exists() and UNTOLD in notes(db)[-1]
    appoint(db)
    settle_night(db, now + 4 * DAY)
    [note] = notes(db, CONDUCTOR, LEAVING)
    assert quoted(str(path)) in note
    settle_night(db, now + 5 * DAY)
    assert path.exists()  # Only one night that counts has warned of it.
    settle_night(db, now + 6 * DAY)
    assert not path.exists() and not notes(db, reader, LEAVING)


def test_without_a_change_the_same_file_leaves_two_nights_after_its_warning(db, warned):
    path, now, _reader = warned(maker=False)
    settle_night(db, now + DAY)
    assert path.exists()
    settle_night(db, now + 2 * DAY)
    assert not path.exists()


def test_the_setting_withdraws_every_agents_note_and_the_next_report_names_again(db, projects, owner, monkeypatch):
    local_only(db, "id-secret", False)
    for name, project in ((AGENT, "id-secret"), ("other", "id-plain")):
        thread(db, name)
        in_project(db, name, project)
    own = make_file(projects / "secret" / ".threads" / AGENT / "working" / "own.txt")
    others = make_file(projects / "plain" / ".threads" / "other" / "working" / "others.txt")
    stuck, ordinary = (make_file(projects / name / "working" / f"{name}.txt") for name in ("secret", "plain"))
    for path in (stuck, ordinary):
        refuse(path, monkeypatch)
    now = local(newest(own) + 5 * DAY, time(23, 59))
    settle_night(db, now)
    settle_night(db, now + DAY)
    settle_night(db, now + 2 * DAY)
    reports = " ".join(notes(db))
    assert quoted(str(stuck)) in reports and quoted(str(ordinary)) in reports
    assert notes(db, AGENT, LEAVING) and notes(db, "other", LEAVING)

    switch(db)
    assert not notes(db) and not notes(db, AGENT, LEAVING) and not notes(db, "other", LEAVING)

    settle_night(db, now + 3 * DAY)
    [report] = notes(db)
    assert quoted(str(ordinary)) in report and stuck.name not in report  # Named, not "already named".
    assert f"It could not remove 1 entry, {HELD.format(1)}." in report
    assert not own.exists() and not others.exists()


def test_a_report_already_delivered_is_not_told_again(db, projects, workspace, owner):
    first = make_file(workspace / "first.txt")
    settle_night(db, local(WHEN))
    assert quoted(first.name) in consume(db)
    db.execute("UPDATE messages SET delivery_state='delivered',write_outcome='accepted'")
    db.commit()
    second = make_file(workspace / "second.txt")
    settle_night(db, local(WHEN) + DAY)
    switch(db)
    settle_night(db, local(WHEN) + 2 * DAY)
    report = notes(db)[-1]
    assert quoted(second.name) in report and first.name not in report
    assert "1 entry undeclared in the top folder, already named, was still there." in report


def test_a_move_withdraws_only_the_moved_agents_notes(db, workspace, warned):
    make_file(workspace / "stray.txt")
    warned(maker=True)
    report = notes(db)
    move(db)
    assert report and notes(db) == report and not notes(db, AGENT, LEAVING)


def test_delivered_notes_and_other_journal_rows_stay(db, projects, workspace, owner):
    stray = make_file(workspace / "stray.txt")
    settle_night(db, local(WHEN))
    assert quoted(stray.name) in consume(db)
    for details in ("not json", None):
        db.execute("INSERT INTO context_change_journal(object_kind,object_id,change_kind,summary,details_json,created_at) "
                   "VALUES ('thread_context',?,'updated','other',?,'t')", (OWNER, details))
    db.commit()
    before = rows(db)
    switch(db)
    assert rows(db) == before


def test_an_agent_that_leaves_an_ordinary_project_keeps_its_note(db, projects, owner):
    thread(db)
    in_project(db, AGENT, "id-plain")
    settle_night(db, due_soon(make_file(projects / "plain" / ".threads" / AGENT / "working" / "ordinary.txt")))
    before = rows(db)
    assert notes(db, AGENT, LEAVING)
    move(db, None)
    assert rows(db)[:len(before)] == before


def test_turning_the_setting_off_withdraws_nothing(db, projects, workspace, owner):
    make_file(workspace / "stray.txt")
    settle_night(db, local(WHEN))
    before = rows(db)
    set_project_cloud_models_off("id-secret", cloud_models_off=False, db=db)
    assert notes(db) and rows(db) == before


@pytest.mark.parametrize("how", ["setting", "move"])
def test_a_change_that_rolls_back_leaves_the_notes_as_they_were(db, warned, monkeypatch, how):
    warned(maker=how == "move")
    before, state = rows(db), load_state(db)

    def fail(*_args, **_kwargs):
        raise sqlite3.OperationalError("full")

    monkeypatch.setattr("core.file_cleanup_notes.withdraw_listings", fail)
    with pytest.raises(sqlite3.OperationalError):
        (switch if how == "setting" else move)(db)
    assert rows(db) == before and load_state(db) == state
    assert locality.cloud_off_project_ids(db=db) == ({"id-secret"} if how == "move" else set())
    assert db.execute("SELECT project_id FROM threads WHERE id=?", (AGENT,)).fetchone()[0] == "id-secret"


@pytest.mark.parametrize("how", ["setting", "move", "role"])
def test_a_change_after_the_paths_were_sorted_has_them_sorted_again(db, projects, owner, monkeypatch, how):
    thread(db)
    thread(db, SUCCESSOR)
    local_only(db, "id-secret", how == "move")
    in_project(db, AGENT, "id-secret")
    path = make_file(projects / "secret" / ".threads" / AGENT / "working" / "payroll.txt")
    if how != "move":
        finish(db, AGENT)
    changed = just_before(monkeypatch, run, "counted_only", {
        "setting": lambda: switch(db), "move": lambda: move(db),
        "role": lambda: set_corsia_agent(SUCCESSOR, db=db)}[how], after=True)
    settle_night(db, due_soon(path))
    assert changed and not notes(db, OWNER, LEAVING)
    if how == "role":
        assert path.name in notes(db, SUCCESSOR, LEAVING)[0]
    else:
        assert not notes(db, AGENT, LEAVING) and UNTOLD in notes(db)[-1]


def end_unwritten(db, reader):
    """End the reader's queued message the way a Stop does."""
    with write_transaction(db, scope="test_end_digest") as connection:
        message = connection.execute(
            "SELECT id,delivery_revision FROM messages WHERE thread_id=? AND delivery_state='queued'", (reader,)).fetchone()
        cancel_queued(connection, reader, *message, error="stopped")


@pytest.mark.parametrize("changes", [False, True])
@pytest.mark.parametrize("how", ["setting", "move"])
def test_a_note_in_a_message_that_ends_unwritten_is_offered_again_only_without_a_change(db, warned, how, changes):
    path, now, reader = warned(maker=how == "move")
    assert path.name in consume(db, reader)
    offered = len(notes(db, reader, LEAVING))
    if changes:
        (switch if how == "setting" else move)(db)
    end_unwritten(db, reader)
    assert len(notes(db, reader, LEAVING)) == offered + (not changes)
    if changes:
        assert path.name not in (consume(db, reader) or "")
        appoint(db)
        settle_night(db, now + DAY)
        assert quoted(str(path)) in notes(db, CONDUCTOR, LEAVING)[-1]
        settle_night(db, now + 2 * DAY)
        assert path.exists()  # The night whose warning never arrived does not count.
        settle_night(db, now + 3 * DAY)
        assert not path.exists()


def test_a_report_in_a_message_that_ends_unwritten_after_a_change_is_told_by_the_next_night(
        db, projects, workspace, owner):
    stray = make_file(workspace / "stray.txt")
    settle_night(db, local(WHEN))
    assert quoted(stray.name) in consume(db)
    switch(db)
    end_unwritten(db, OWNER)
    assert len(notes(db)) == 1
    settle_night(db, local(WHEN) + DAY)
    assert quoted(stray.name) in notes(db)[-1]


def test_what_waits_is_looked_up_by_thread_not_read_from_the_whole_history(db, warned):
    warned(maker=True)
    plans = []

    class Explained:
        def execute(self, sql, values=()):
            if "CROSS JOIN" in sql:
                plans.append(" ".join(row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}", values)))
            return db.execute(sql, values)

    withdraw_unread_notes(Explained())
    db.commit()
    journal, queued = plans
    assert "idx_context_changes_object (object_kind=? AND object_id=? AND seq>?)" in journal
    assert "idx_messages_queued_inputs (thread_id=? AND delivery_state=?" in queued
