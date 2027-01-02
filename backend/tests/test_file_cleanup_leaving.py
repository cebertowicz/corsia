"""The one note an agent gets about files due to leave: its own, and those of agents no longer active."""

from datetime import datetime, time, timedelta, timezone
import json
import sqlite3

import pytest

from core.file_cleanup_state import load_state, save_state
from infra.corsia_agent import set_corsia_agent
from infra.passive_digest import NOTE_LINE_LIMIT
from jobs import file_cleanup_run as run
from prompts import file_cleanup_text as text
from tests.file_cleanup_helpers import (  # noqa: F401
    AGENT, DAY, agent, db, just_before, make_file, newest, removals, workspace,
)
from tests.test_file_cleanup_names import LEAVING, local_only, projects  # noqa: F401
from tests.test_file_cleanup_night import local, state, thread
from tests.test_file_cleanup_notes import OWNER, SUCCESSOR, consume, notes, owner, settle_night  # noqa: F401
from tests.test_keep_file_tool import _keep, on_the_test_connection  # noqa: F401

NIGHT = "2026-12-25"
DATE = datetime(2026, 12, 26, tzinfo=timezone.utc)
KEEP = ("Keep only what you or a later step still needs, by calling keep_file with its path exactly as quoted here. "
        "Let the rest go; the person doesn't need to hear about it.")


def finished(db, name, above=AGENT, *, title=None, project=None):
    thread(db, name)
    db.execute("UPDATE threads SET agent_status='finished',spawned_by=?,title=?,project_id=? WHERE id=?",
               (above, title, project, name))
    db.commit()


async def test_a_night_warns_the_parent_which_keeps_a_folder_as_quoted(
        db, workspace, agent, owner, on_the_test_connection, monkeypatch):
    thread(db)
    finished(db, "worker", title='The "report" worker')
    theirs = workspace / ".threads" / "worker"
    own = make_file(agent / "working" / "own.txt")
    plain = make_file(theirs / "working" / "aaa-plain" / "notes.txt").parent
    needed = make_file(theirs / "working" / "needed" / "work.txt").parent
    due = max(newest(path) for path in (own, plain, needed)) + 7 * DAY
    now = local(due - DAY, time(18))
    in_transaction: list[bool] = []
    just_before(monkeypatch, run, "find_warnings", lambda: in_transaction.append(db.in_transaction))
    settle_night(db, now)
    assert in_transaction == [False]

    [note] = notes(db, AGENT, LEAVING)
    name = text.quoted('The "report" worker')
    assert note.index("3 files or folders, yours and from 1 agent not active there now, were due to leave unless kept") \
        < note.index("Yours:") < note.index(text.quoted(str(own))) < note.index(f"From {name}, not active there now:") \
        < note.index(text.quoted(str(plain))) < note.index(text.quoted(str(needed)))
    assert note.endswith(KEEP)
    assert not notes(db, "worker", LEAVING) and not notes(db, OWNER, LEAVING)

    path = json.JSONDecoder().raw_decode(note, note.index(text.quoted(str(needed))))[0]
    assert json.loads(await _keep(path, AGENT, workspace))["entry"] == str(needed)
    run.run_once(db, local(due + DAY))
    assert needed.exists() and not plain.exists() and not own.exists()
    assert str(plain) in removals(db) and str(needed) not in removals(db)


def test_no_note_is_worded_while_the_database_is_held(db, agent, owner, monkeypatch):
    thread(db)
    path = make_file(agent / "working" / "own.txt")
    held: list[bool] = []
    just_before(monkeypatch, text, "leaving_note", lambda: held.append(db.in_transaction))
    settle_night(db, local(newest(path) + 6 * DAY, time(18)))
    assert held == [False] and text.quoted(str(path)) in notes(db, AGENT, LEAVING)[0]


def change(db, thread_id, **columns):
    db.execute(f"UPDATE threads SET {','.join(f'{name}=?' for name in columns)} WHERE id=?", (*columns.values(), thread_id))
    db.commit()


def conduct(db, project, thread_id):
    db.execute("UPDATE projects SET conductor_thread_id=? WHERE id=?", (thread_id, project))
    db.commit()


def told(db):
    """Each agent with a leaving note, and the note."""
    return {row[0]: row[1] for row in db.execute(
        "SELECT object_id,summary FROM context_change_journal WHERE json_extract(details_json,'$.kind')=?", (LEAVING,))}


@pytest.mark.parametrize(("starter_project", "conductor", "reader"), [
    ("id-secret", False, AGENT), ("id-secret", True, AGENT), ("id-plain", True, "lead"), (None, True, "lead"),
    ("id-plain", False, None), (None, False, None)])
async def test_a_finished_agent_in_a_local_only_project_is_named_only_to_one_that_may_keep_its_files(
        db, projects, workspace, owner, on_the_test_connection, starter_project, conductor, reader):
    thread(db)
    change(db, AGENT, project_id=starter_project)
    thread(db, "lead")
    change(db, "lead", project_id="id-secret")
    if conductor:
        conduct(db, "id-secret", "lead")
    finished(db, "worker", title="Merger model", project="id-secret")
    path = make_file(projects / "secret" / ".threads" / "worker" / "working" / "payroll.txt")
    settle_night(db, local(newest(path) + 6 * DAY, time(18)))

    assert list(told(db)) == ([reader] if reader else [])
    report = " ".join(notes(db))
    assert ("It left 1 entry in place that was due to leave, because it found no agent to warn. It stays until it finds "
            "one, and it looks again each night. There is nothing for you to do, and the person doesn't need to hear "
            "about it." in report) is (reader is None)
    assert "payroll" not in report and "Merger" not in report
    for one in (AGENT, "lead", OWNER):
        # The agent that started it keeps what it could keep before, warned or not.
        if one != reader and (one, starter_project) != (AGENT, "id-secret"):
            assert (await _keep(str(path), one, workspace)).startswith("Error")
    if reader:
        [note] = told(db).values()
        assert text.quoted(str(path)) in note and 'From "Merger model", not active there now:' in note
        assert json.loads(await _keep(str(path), reader, workspace))["entry"] == str(path)


def test_a_finished_agent_set_to_local_only_is_given_by_its_id_and_another_by_its_title(db, workspace):
    thread(db)
    finished(db, "quiet", title="Merger model")
    finished(db, "worker", title="Report writer")
    change(db, "quiet", local_only=1)
    paths = [make_file(workspace / ".threads" / name / "working" / "notes.txt") for name in ("quiet", "worker")]
    settle_night(db, local(max(newest(path) for path in paths) + 6 * DAY, time(18)))

    assert list(told(db)) == [AGENT]
    [note] = told(db).values()
    assert 'From "quiet", not active' in note and 'From "Report writer", not active' in note
    assert "Merger" not in note and all(text.quoted(str(path)) in note for path in paths)


@pytest.mark.parametrize("conductor", [True, False])
def test_files_an_agent_left_in_a_project_it_may_no_longer_open_go_to_that_projects_conductor(
        db, projects, owner, conductor):
    thread(db)
    change(db, AGENT, project_id="id-plain")
    thread(db, "lead")
    change(db, "lead", project_id="id-secret")
    if conductor:
        conduct(db, "id-secret", "lead")
    path = make_file(projects / "secret" / ".threads" / AGENT / "working" / "payroll.txt")
    settle_night(db, local(newest(path) + 6 * DAY, time(18)))
    assert list(told(db)) == (["lead"] if conductor else [])
    # It is still active, only not there, and its title stays with it.
    assert all(f'From "{AGENT}", not active there now:' in note for note in told(db).values())


def test_a_setting_nobody_can_read_warns_nobody_and_the_night_still_ends(db, workspace, agent, owner, monkeypatch):
    from llm import locality

    thread(db)
    finished(db, "worker", title="Merger model")
    own = make_file(agent / "working" / "own.txt")
    make_file(workspace / ".threads" / "worker" / "working" / "payroll.txt")

    def unreadable(*, db):
        raise sqlite3.OperationalError("private")

    monkeypatch.setattr(locality, "cloud_off_project_ids", unreadable)
    now = local(newest(own) + 6 * DAY, time(18))
    settle_night(db, now)
    report = notes(db)[-1]
    assert not told(db)
    assert ("It left 2 entries in place that were due to leave, because it found no agent to warn. They stay until it "
            "finds one, and it looks again each night.") in report
    assert not any(word in report for word in ("Merger", "payroll", "own.txt", "private"))
    assert state(db, now)[0] == "ok" and state(db, now)[1]["notes_written"]


@pytest.fixture
def warned_early(db, workspace, owner):
    """Warn the CORSIA agent on the first of the two nights before the files at these places leave."""
    thread(db, SUCCESSOR)
    finished(db, "worker", above=None)

    def warn(*names, problems=True):
        paths = [make_file(workspace / ".threads" / name / "working" / "report.txt") for name in names]
        now = local(max(newest(path) for path in paths) + 5 * DAY, time(23, 59))
        settle_night(db, now)
        if not problems:
            save_state(db, {key: value for key, value in load_state(db).items() if key != "problems"})
            db.commit()
        [note] = notes(db, OWNER, LEAVING)
        return paths, note, now
    return warn


@pytest.mark.parametrize("problems", [True, False])
@pytest.mark.parametrize("names", [("worker",), (OWNER, "worker")])
def test_a_role_change_withdraws_an_unread_note_about_another_agents_files(db, warned_early, names, problems):
    paths, note, now = warned_early(*names, problems=problems)
    assert text.quoted(str(paths[-1])) in note
    set_corsia_agent(SUCCESSOR, db=db)
    assert not notes(db, OWNER, LEAVING) and paths[-1].name not in consume(db)
    settle_night(db, now + DAY)
    [told] = notes(db, SUCCESSOR, LEAVING)
    assert text.quoted(str(paths[-1])) in told
    # What was the previous holder's own is still its own.
    assert [text.quoted(str(path)) in own for path, own in zip(paths[:-1], notes(db, OWNER, LEAVING), strict=True)] \
        == [True] * (len(paths) - 1)


@pytest.mark.parametrize("problems", [True, False])
def test_a_role_change_leaves_a_note_about_the_previous_holders_own_files(db, warned_early, problems):
    _paths, note, _now = warned_early(OWNER, problems=problems)
    set_corsia_agent(SUCCESSOR, db=db)
    assert notes(db, OWNER, LEAVING) == [note]
    assert note in consume(db)


def test_a_role_change_leaves_a_note_already_delivered(db, warned_early):
    _paths, note, _now = warned_early("worker")
    assert note in consume(db)
    set_corsia_agent(SUCCESSOR, db=db)
    assert notes(db, OWNER, LEAVING) == [note]
    assert db.execute("SELECT 1 FROM messages WHERE thread_id=? AND instr(content,?)", (OWNER, note)).fetchone()


def test_a_role_change_that_fails_withdraws_nothing(db, warned_early, monkeypatch):
    from infra import conductor

    _paths, note, _now = warned_early("worker")

    def fail(*_args):
        raise RuntimeError("the change fails after the withdrawal")

    monkeypatch.setattr(conductor, "bump_context_epochs", fail)
    with pytest.raises(RuntimeError):
        set_corsia_agent(SUCCESSOR, db=db)
    assert notes(db, OWNER, LEAVING) == [note]


def item(path, *, agent=None, days=0):
    folder = f"/ws/.threads/{agent or 'me'}"
    return text.Leaving(f"{folder}/{path}", DATE + days * DAY, folder, agent)


def test_an_agents_own_note_keeps_its_one_sentence():
    one = text.leaving_note(NIGHT, [item("a")], timezone.utc)
    assert one == (f"File cleanup, night of {NIGHT}: 1 of your files or folders was due to leave unless kept (dates are "
                   f'this computer\'s local dates): "/ws/.threads/me/a" on or after 2026-12-26. {KEEP}')
    seven = text.leaving_note(NIGHT, [item(f"working/{name}") for name in "abcdefg"], timezone.utc)
    assert f'; and 2 more, in "/ws/.threads/me/working". {KEEP}' in seven


def test_five_are_named_across_all_agents_soonest_first_and_grouped():
    items = [item("early"), item("late", days=2), item("clone", agent="B", days=2),
             item("x", agent="A", days=1), item("y", agent="B", days=1), item("z", agent="C", days=2),
             item("w", agent="C", days=2)]
    note = text.leaving_note(NIGHT, items, timezone.utc)
    assert note == (
        f"File cleanup, night of {NIGHT}: 7 files or folders, yours and from 3 agents not active there now, were due to leave "
        "unless kept (dates are this computer's local dates). "
        'Yours: "/ws/.threads/me/early" on or after 2026-12-26. '
        'From "A", not active there now: "/ws/.threads/A/x" on or after 2026-12-27. '
        'From "B", not active there now: "/ws/.threads/B/y" on or after 2026-12-27; '
        '"/ws/.threads/B/clone" on or after 2026-12-28. '
        'From "C", not active there now: "/ws/.threads/C/w" on or after 2026-12-28. '
        'Not named here: 1 more of yours and 1 more from 1 agent not active there now, in "/ws/.threads". ' + KEEP)


def test_a_long_name_is_cut_and_a_long_path_never_is():
    long_path = "p" * 900
    items = [item(long_path + str(index), agent='"' * 200) for index in range(3)]
    note = text.leaving_note(NIGHT, items, timezone.utc)
    assert len(note) <= NOTE_LINE_LIMIT and note.count(long_path) == 1
    name = json.JSONDecoder().raw_decode(note, note.index("From ") + 5)[0]
    assert name.endswith("...") and len(text.quoted(name)) <= text.AGENT_NAME_MAX
    assert f"{text.quoted(items[0].path)} on or after" in note
    too_long = text.leaving_note(NIGHT, [item("p" * 2500)], timezone.utc)
    assert too_long.endswith("due to leave unless kept, with paths too long to name here.") and "ppp" not in too_long


def test_thousands_of_entries_from_hundreds_of_agents_fit_one_note_read_before_its_write(
        db, workspace, owner, monkeypatch):
    thread(db)
    agents, entries = 300, 5000
    for index in range(agents):
        finished(db, f"worker-{index:03d}", title=f"Worker {index}")
    leaving: dict[str, dict] = {}
    for index in range(entries):
        name = f"worker-{index % agents:03d}"
        path = workspace / ".threads" / name / "working" / f"item-{index:04d}"
        leaving.setdefault(name, {})[str(path)] = (
            when := (DATE + timedelta(seconds=index)).isoformat(), when)

    from core.file_cleanup_warned import find_warnings

    reads: list[bool] = []
    db.set_trace_callback(lambda sql: reads.append(db.in_transaction) if sql.lstrip().upper().startswith("SELECT") else None)
    try:
        warned = find_warnings(db, leaving)
    finally:
        db.set_trace_callback(None)
    assert list(warned.by_reader) == [AGENT] and warned.unwarned == 0
    assert len(reads) < 2 * agents and not any(reads)  # Each agent is read once, not once an entry.

    note = text.leaving_note(NIGHT, warned.by_reader[AGENT], timezone.utc)
    assert len(note) <= NOTE_LINE_LIMIT and note.count(" on or after ") == 5
    assert "5000 files or folders, from 300 agents not active there now, were due to leave" in note
    assert f"4995 more from 300 agents not active there now, in {text.quoted(str(workspace / '.threads'))}." in note
    assert "item-0000" in note
