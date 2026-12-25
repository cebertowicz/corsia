"""Cleanup findings through the real passive journal and input FIFO."""

from datetime import time
import errno
import json

import pytest

from core import file_cleanup_remove
from core.file_cleanup_notes import REPORT_KIND
from core.file_cleanup_state import load_state
from infra.corsia_agent import set_corsia_agent
from infra.database import write_transaction
from infra.passive_changes import append_thread_context_note, materialize_pending_digest, reoffer_unwritten_notes
from infra.passive_digest import DETAIL_LIMIT, NOTE_LINE_LIMIT
from jobs import file_cleanup_run as run
from prompts.file_cleanup_text import quoted
from tests.file_cleanup_helpers import (  # noqa: F401
    AGENT, DAY, WHEN, agent, db, make_file, newest, removals, workspace,
)
from tests.test_file_cleanup_night import local, state, thread

OWNER, SUCCESSOR = "workspace-owner", "next-owner"


def notes(db, recipient=OWNER, kind=REPORT_KIND):
    return [row[0] for row in db.execute(
        "SELECT summary FROM context_change_journal WHERE object_id=? AND json_extract(details_json,'$.kind')=? "
        "ORDER BY seq", (recipient, kind),
    )]


def consume(db, owner=OWNER):
    with write_transaction(db, scope="test_materialize_cleanup_note") as connection:
        pending = materialize_pending_digest(connection, owner)
        if pending is None:
            return ""
        return connection.execute("SELECT content FROM messages WHERE id=?", (pending.message_id,)).fetchone()[0]


@pytest.fixture
def owner(db):
    thread(db, OWNER)
    set_corsia_agent(OWNER, db=db)
    return OWNER


def refuse(path, monkeypatch):
    actual = file_cleanup_remove.atomic_rename_noreplace_at

    attempts = []

    def rename(source, name, *args, **kwargs):
        if name == path.name:
            attempts.append(name)
            raise PermissionError(errno.EACCES, "private fault", str(path))
        return actual(source, name, *args, **kwargs)

    monkeypatch.setattr(file_cleanup_remove, "atomic_rename_noreplace_at", rename)
    return attempts


def settle_night(db, now):
    run.run_once(db, now)
    run.run_once(db, now)


def test_named_then_counted_then_cleared_and_named_again(db, workspace, agent, owner, monkeypatch):
    stuck = make_file(agent / "working" / "stuck.txt")
    stray = make_file(workspace / "stray.txt")
    now = local(WHEN)
    with monkeypatch.context() as patch:
        attempts = refuse(stuck, patch)
        settle_night(db, now)
        assert quoted(str(stuck)) in notes(db)[-1] and quoted(stray.name) in notes(db)[-1]
        assert "private fault" not in notes(db)[-1]
        assert stuck.exists() and stray.exists()
        assert db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
        assert quoted(str(stuck)) in consume(db)
        assert db.execute("SELECT json_extract(metadata,'$.event_disposition') FROM messages "
                          "WHERE id LIKE 'context-digest:%'").fetchone()[0] == "passive"
        for offset in (1, 2):
            night = now + offset * DAY
            settle_night(db, night)
            assert len(attempts) == offset + 1
            assert state(db, night)[0] == "ok"
            assert "1 entry it could not remove on earlier nights, already named" in notes(db)[-1]
            assert quoted(str(stuck)) not in notes(db)[-1] and quoted(stray.name) not in notes(db)[-1]
        reports = notes(db)
        assert len(reports) == len(attempts) == 3
        assert sum(quoted(str(stuck)) in report for report in reports) == 1
        assert all("failed" not in report for report in reports)
        assert not load_state(db)["problems"]["failures"]
    stray.unlink()
    settle_night(db, now + 3 * DAY)
    problems = load_state(db)["problems"]
    assert not problems["stuck"] and not problems["undeclared"]
    assert not stuck.exists() and not stray.exists()
    make_file(stray)
    settle_night(db, now + 4 * DAY)
    assert quoted(stray.name) in notes(db)[-1]


def test_unchecked_neither_counts_nor_clears_and_independent_checks_still_name(db, workspace, agent, owner, monkeypatch):
    now = local(WHEN)
    old = make_file(workspace / "old.txt")
    stuck = make_file(agent / "working" / "refused.txt")
    with monkeypatch.context() as patch:
        refuse(stuck, patch)
        settle_night(db, now)
    old_record = dict(load_state(db)["problems"]["undeclared"][old.name])
    another = make_file(agent / "working" / "other.txt")

    def workspace_failure(_db):
        raise OSError(errno.EIO, "private top check")

    with monkeypatch.context() as patch:
        refuse(another, patch)
        patch.setattr(run, "undeclared_top_entries", workspace_failure)
        settle_night(db, now + DAY)
    assert quoted(str(another)) in notes(db)[-1]
    assert "could not check the workspace's top folder" in notes(db)[-1]
    assert "undeclared in the top folder, already named" not in notes(db)[-1]
    assert old_record == load_state(db)["problems"]["undeclared"][old.name]

    third = make_file(workspace / "third.txt")
    old_stuck = dict(load_state(db)["problems"]["stuck"][str(another)])

    def cleanup_failure(*args, **kwargs):
        raise OSError(errno.EIO, "private work-area check")

    with monkeypatch.context() as patch:
        patch.setattr(run, "run_cleanup", cleanup_failure)
        settle_night(db, now + 2 * DAY)
    assert quoted(third.name) in notes(db)[-1]
    cause = json.loads(db.execute("SELECT result_json FROM fact_extraction_runs ORDER BY run_date DESC").fetchone()[0])[
        "cleanup_unchecked"]
    assert cause and notes(db)[-1].count(quoted(cause)) == 1  # Given as the night's failure, so not again.
    assert "It failed and its one retry did not finish." in notes(db)[-1]
    assert "could not complete the work-area check" not in notes(db)[-1]
    assert quoted(str(another)) not in notes(db)[-1]
    assert old_stuck == load_state(db)["problems"]["stuck"][str(another)]


def test_a_failed_night_left_out_for_length_still_gives_what_stopped_the_work_area_check(db, workspace, monkeypatch):
    """Nights fail for weeks with no CORSIA agent to tell; the first one is then told of the oldest."""
    def cleanup_failure(*args, **kwargs):
        raise PermissionError(errno.EACCES, "private")

    monkeypatch.setattr(run, "run_cleanup", cleanup_failure)
    nights = 30
    for offset in range(nights):
        settle_night(db, local(WHEN) + offset * DAY)
    thread(db, OWNER)
    set_corsia_agent(OWNER, db=db)
    settle_night(db, local(WHEN) + nights * DAY)
    [note] = notes(db)
    assert "It failed and its one retry" not in note and "more remain to be named" in note
    assert "It could not complete the work-area check: " in note and len(note) <= NOTE_LINE_LIMIT


def test_retry_combines_leaving_entries_and_deduplicates_names(db, workspace, agent, owner, monkeypatch):
    thread(db)
    first = make_file(agent / "working" / "first.txt")
    second = make_file(agent / "working" / "second.txt")
    now = local(newest(second) + 6 * DAY)

    def workspace_failure(_db):
        raise OSError(errno.EIO, "top check")

    with monkeypatch.context() as patch:
        patch.setattr(run, "undeclared_top_entries", workspace_failure)
        run.run_once(db, now)
        assert notes(db, AGENT, "file_cleanup.leaving") == []
        first.unlink()
        run.run_once(db, now)
    [note] = notes(db, AGENT, "file_cleanup.leaving")
    assert note.count(quoted(str(first))) == note.count(quoted(str(second))) == 1
    assert "could not check the workspace's top folder" in notes(db)[-1]
    assert state(db, now)[0] == "ended"
    settle_night(db, now)
    assert notes(db, AGENT, "file_cleanup.leaving") == [note]


def test_unread_report_withdrawal_survives_change_back_and_no_holder(db, workspace, owner):
    thread(db, SUCCESSOR)
    path = make_file(workspace / "stray.txt")
    now = local(WHEN)
    settle_night(db, now)
    assert quoted(path.name) in notes(db)[-1]
    set_corsia_agent(SUCCESSOR, db=db)
    assert not notes(db)
    set_corsia_agent(OWNER, db=db)
    assert quoted(path.name) not in consume(db)
    set_corsia_agent(None, db=db)
    settle_night(db, now + DAY)
    assert not notes(db) and not notes(db, SUCCESSOR)
    assert "told_to" not in load_state(db)["problems"]["undeclared"][path.name]
    set_corsia_agent(SUCCESSOR, db=db)
    settle_night(db, now + 2 * DAY)
    assert quoted(path.name) in consume(db, SUCCESSOR)


@pytest.mark.parametrize("gone", ["DELETE FROM threads WHERE id=?",
                                  "UPDATE threads SET lifecycle_state='archived' WHERE id=?"])
def test_what_a_corsia_agent_that_is_gone_never_read_is_told_to_the_next_one(
        db, workspace, agent, owner, monkeypatch, gone):
    stray, stuck = make_file(workspace / "stray.txt"), make_file(agent / "working" / "stuck.txt")
    refuse(stuck, monkeypatch)
    db.execute(gone, (OWNER,))
    db.commit()
    now = local(WHEN)
    for night in (now, now + DAY):
        run.run_once(db, night)
        status, result = state(db, night)
        assert (status, result["attempt"], result["notes_written"]) == ("ok", 1, True)

    thread(db, SUCCESSOR)
    set_corsia_agent(SUCCESSOR, db=db)
    run.run_once(db, now + 2 * DAY)

    told = consume(db, SUCCESSOR)
    assert quoted(stray.name) in told and quoted(str(stuck)) in told


def test_report_already_in_a_queued_input_is_left_in_place(db, workspace, owner):
    thread(db, SUCCESSOR)
    path = make_file(workspace / "stray.txt")
    settle_night(db, local(WHEN))
    assert quoted(path.name) in consume(db)
    set_corsia_agent(SUCCESSOR, db=db)
    assert db.execute("SELECT 1 FROM messages WHERE thread_id=? AND content LIKE ?",
                      (owner, f"%{path.name}%")).fetchone()


def test_crowded_out_name_reaches_the_agent_on_a_later_night(db, workspace, owner):
    path = make_file(workspace / "stray.txt")
    now = local(WHEN)
    settle_night(db, now)
    with write_transaction(db, scope="test_crowd_cleanup_note") as connection:
        for index in range(DETAIL_LIMIT):
            append_thread_context_note(connection, thread_id=owner, summary=f"New detail {index}")
    assert f"New detail {DETAIL_LIMIT - 1}" in (digest := consume(db))
    assert quoted(path.name) not in digest
    settle_night(db, now + DAY)
    assert quoted(path.name) in consume(db)
    settle_night(db, now + 2 * DAY)
    assert quoted(path.name) not in (digest := consume(db)) and "already named" in digest


def test_reoffered_name_can_be_crowded_out_and_named_again(db, workspace, owner):
    path = make_file(workspace / "stray.txt")
    now = local(WHEN)
    settle_night(db, now)
    assert quoted(path.name) in consume(db)
    settle_night(db, now + DAY)  # The first digest is still queued.
    with write_transaction(db, scope="test_reoffer_cleanup_note") as connection:
        digest = connection.execute("SELECT id FROM messages WHERE id LIKE 'context-digest:%'").fetchone()[0]
        connection.execute("UPDATE messages SET delivery_state='cancelled',write_outcome='proved_no_write' WHERE id=?", (digest,))
        reoffer_unwritten_notes(connection, (digest,))
        for index in range(DETAIL_LIMIT):
            append_thread_context_note(connection, thread_id=owner, summary=f"New detail {index}")
    assert quoted(path.name) not in consume(db)
    settle_night(db, now + 2 * DAY)
    assert quoted(path.name) in consume(db)


def test_own_files_warn_before_removal_and_a_finished_agents_warn_the_one_above(db, workspace, agent, owner):
    thread(db)
    name = 'report"\ncafé.txt'
    own = make_file(agent / "working" / name)
    shared = make_file(workspace / "working" / "scripts" / "read-daily.txt")
    stray = make_file(workspace / name)
    finished_id = "finished"
    thread(db, finished_id)
    finished = make_file(workspace / ".threads" / finished_id / "working" / "done.txt")
    db.execute("UPDATE threads SET agent_status='finished' WHERE id=?", (finished_id,))
    db.commit()
    deadline = max(newest(own), newest(shared), newest(finished)) + 7 * DAY
    now = local(deadline - DAY, time(18))
    settle_night(db, now)
    [note] = notes(db, AGENT, "file_cleanup.leaving")
    assert quoted(str(own)) in note and shared.name not in note
    assert not notes(db, finished_id, "file_cleanup.leaving")
    [above] = notes(db, OWNER, "file_cleanup.leaving")  # Nobody started it, so the CORSIA agent is told.
    assert quoted(str(finished)) in above and quoted(str(own)) not in above
    assert quoted(stray.name) in notes(db)[-1]
    assert "café" in note and "\\n" in note and "\\\"" in note
    assert db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0  # passive only
    run.run_once(db, local(deadline + DAY))
    assert removals(db).count(str(own)) == 1 and stray.exists()


def test_report_names_fit_and_overflow_is_named_later(db, workspace, owner):
    paths = [make_file(workspace / f"{index:02d}-{'x' * 220}.txt") for index in range(15)]
    now = local(WHEN)
    settle_night(db, now)
    note = notes(db)[-1]
    assert len(note) <= NOTE_LINE_LIMIT and "more remain to be named" in note
    names_first = {path.name for path in paths if quoted(path.name) in note}
    assert 0 < len(names_first) < len(paths)
    assert all(("told_to" in record) == (name in names_first)
               for name, record in load_state(db)["problems"]["undeclared"].items())
    consume(db)
    settle_night(db, now + DAY)
    note = notes(db)[-1]
    assert len(note) <= NOTE_LINE_LIMIT
    assert any(quoted(path.name) in note for path in paths if path.name not in names_first)
    assert not any(quoted(name) in note for name in names_first)
