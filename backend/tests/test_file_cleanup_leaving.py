"""The one note an agent gets about files due to leave: its own, and those of agents no longer active."""

from datetime import datetime, time, timedelta, timezone
import json
import sqlite3

import pytest

from core.file_cleanup_state import load_state, save_state
from infra.corsia_agent import set_corsia_agent
from infra.passive_digest import NOTE_LINE_LIMIT
from infra.queries import thread_is_available
from jobs import file_cleanup_run as run
from prompts import file_cleanup_text as text
from tests.file_cleanup_helpers import (  # noqa: F401
    AGENT, DAY, agent, db, just_before, make_file, newest, removals, workspace,
)
from tests.test_file_cleanup_names import LEAVING, local_only, projects  # noqa: F401
from tests.test_file_cleanup_night import local, state, thread
from tests.test_file_cleanup_notes import OWNER, SUCCESSOR, consume, notes, owner, settle_night  # noqa: F401
from tests.test_keep_file_tool import _keep, on_the_test_connection  # noqa: F401
from tools import delegation_send_context as send_rule

NIGHT = "2026-12-25"
DATE = datetime(2026, 12, 26, tzinfo=timezone.utc)
HOLDS = " (holds a Git repository; not checked for unsaved work)"
KEEP = ("Keep only what you or a later step still needs, by calling keep_file with its path exactly as quoted here. "
        "Let the rest go; the person doesn't need to hear about it.")
CANT_OPEN = "You can't open or keep these from here. If you still need one, "
ASK = "ask that project's conductor"


def finished(db, name, above=AGENT, *, title=None, project=None):
    thread(db, name)
    db.execute("UPDATE threads SET agent_status='finished',spawned_by=?,title=?,project_id=? WHERE id=?",
               (above, title, project, name))
    db.commit()


async def test_a_night_warns_the_parent_which_keeps_the_clone_as_quoted(
        db, workspace, agent, owner, on_the_test_connection, monkeypatch):
    thread(db)
    finished(db, "worker", title='The "report" worker')
    theirs = workspace / ".threads" / "worker"
    own = make_file(agent / "working" / "own.txt")
    plain = make_file(theirs / "working" / "aaa-plain" / "notes.txt").parent
    clone = make_file(theirs / "working" / "clone" / ".git" / "HEAD").parent.parent
    make_file(clone / "work.txt")
    due = max(newest(path) for path in (own, plain, clone)) + 7 * DAY
    now = local(due - DAY, time(18))
    in_transaction: list[bool] = []
    just_before(monkeypatch, run, "find_warnings", lambda: in_transaction.append(db.in_transaction))
    settle_night(db, now)
    assert in_transaction == [False]

    [note] = notes(db, AGENT, LEAVING)
    name = text.quoted('The "report" worker')
    assert note.index("3 files or folders, yours and from 1 agent not active now, were due to leave unless kept") \
        < note.index(f"From {name}, not active now:") < note.index(text.quoted(str(clone)) + HOLDS) \
        < note.index(text.quoted(str(plain))) < note.index("Yours:") < note.index(text.quoted(str(own)))
    assert note.count(HOLDS) == 1 and note.endswith(KEEP)
    assert not notes(db, "worker", LEAVING) and not notes(db, OWNER, LEAVING)

    path = json.JSONDecoder().raw_decode(note, note.index(text.quoted(str(clone))))[0]
    assert json.loads(await _keep(path, AGENT, workspace))["entry"] == str(clone)
    run.run_once(db, local(due + DAY))
    assert clone.exists() and not plain.exists() and not own.exists()
    assert str(plain) in removals(db) and str(clone) not in removals(db)


@pytest.mark.parametrize(("reader_project", "named"), [("id-secret", True), ("id-plain", False), (None, False)])
def test_a_finished_agent_in_a_local_only_project_is_named_only_inside_it(
        db, projects, owner, reader_project, named):
    thread(db)
    db.execute("UPDATE threads SET project_id=? WHERE id=?", (reader_project, AGENT))
    finished(db, "worker", title="Merger model", project="id-secret")
    path = make_file(projects / "secret" / ".threads" / "worker" / "working" / "payroll.txt")
    settle_night(db, local(newest(path) + 6 * DAY, time(18)))

    told = {row[0]: row[1] for row in db.execute(
        "SELECT object_id,summary FROM context_change_journal WHERE json_extract(details_json,'$.kind')=?", (LEAVING,))}
    assert list(told) == [AGENT if named else OWNER]
    [note] = told.values()
    assert ("payroll" in note) is ("Merger model" in note) is ("keep_file" in note) is named
    if not named:
        assert note == (
            f"File cleanup, night of {local(newest(path) + 6 * DAY).date()}: 1 file or folder, from 1 agent not active "
            'now, was due to leave within 2 days, not named here: held in a project set to Local models only ("secret": '
            "1). You can't open or keep these from here. If you still need one, ask that project's conductor; "
            "otherwise do nothing.")


def change(db, thread_id, **columns):
    db.execute(f"UPDATE threads SET {','.join(f'{name}=?' for name in columns)} WHERE id=?", (*columns.values(), thread_id))
    db.commit()


def send_error(db):
    """What the send tool answers when the agent writes to the CORSIA agent."""
    sender = dict(db.execute("SELECT * FROM threads WHERE id=?", (AGENT,)).fetchone())
    return send_rule.native_send_scope_error(
        current=sender, target_payload=send_rule.fetch_send_target(OWNER, sender["user_id"], sender["project_id"], db=db),
        from_thread_id=AGENT, target_thread_id=OWNER, requested_scope_id=None, backend_bound=True)


@pytest.fixture
def moved(db, projects):
    """A registered agent now in another project, whose own file is still in the one set to Local models only."""
    thread(db)
    change(db, AGENT, project_id="id-plain", agent_enabled=1)
    path = make_file(projects / "secret" / ".threads" / AGENT / "working" / "payroll.txt")
    return local(newest(path) + 6 * DAY, time(18))


@pytest.mark.parametrize(("title", "name"), [
    (None, '"the CORSIA agent"'), ("CORSIA", '"CORSIA"'), ('The "front" desk', '"The \\"front\\" desk"')])
def test_a_reader_that_cant_open_its_files_is_sent_to_the_corsia_agent_by_name(db, moved, owner, title, name):
    change(db, OWNER, title=title)
    settle_night(db, moved)
    [note] = notes(db, AGENT, LEAVING)
    assert note.endswith(f"1). {CANT_OPEN}ask {name} (thread {OWNER}), who can reach that project's conductor; "
                         "otherwise do nothing.")


ARCHIVED = {"lifecycle_state": "archived", "archived_reason": "user"}


@pytest.mark.parametrize(("reader", "conducts", "corsia_agent", "named"), [
    ({}, False, {}, True),
    ({"agent_enabled": 0}, True, {}, True),
    ({"agent_enabled": 0}, False, {}, False),
    ({"agent_enabled": 0, "project_id": None}, False, {}, True),
    ({}, False, ARCHIVED, False),
    ({"project_id": None}, False, ARCHIVED, False),
    ({}, False, {"agent_status": "finished"}, False),
], ids=["registered", "conductor", "ordinary chat", "workspace chat", "archived", "archived, same scope", "finished"])
def test_a_note_names_the_corsia_agent_only_to_a_reader_whose_message_would_go_through(
        db, moved, owner, reader, conducts, corsia_agent, named):
    if reader:
        change(db, AGENT, **reader)
    if conducts:
        db.execute("UPDATE projects SET conductor_thread_id=? WHERE id='id-plain'", (AGENT,))
        db.commit()
    if corsia_agent:
        change(db, OWNER, **corsia_agent)
    settle_night(db, moved)
    [note] = notes(db, AGENT, LEAVING)
    assert (f"(thread {OWNER}), who can reach" in note) is named
    assert note.endswith(f"{CANT_OPEN}tell the person; otherwise do nothing.") is not named
    # The scope rule passes a message inside one scope; the send itself then refuses an archived thread.
    available = thread_is_available(db.execute("SELECT * FROM threads WHERE id=?", (OWNER,)).fetchone())
    assert (send_error(db) is None and available) is named


def test_a_send_rule_nobody_can_read_leaves_the_person_to_tell_and_the_night_still_ends(
        db, moved, owner, monkeypatch):
    def unreadable(*_args, **_kwargs):
        raise sqlite3.OperationalError("private")

    monkeypatch.setattr(send_rule, "fetch_send_target", unreadable)
    settle_night(db, moved)
    [note] = notes(db, AGENT, LEAVING)
    assert note.endswith(f"{CANT_OPEN}tell the person; otherwise do nothing.")
    assert state(db, moved)[0] == "ok" and state(db, moved)[1]["notes_written"]


def test_the_send_rule_is_not_read_for_a_note_that_names_everything(db, workspace, agent, owner, monkeypatch):
    thread(db)
    asked = []
    monkeypatch.setattr(send_rule, "fetch_send_target", lambda *args, **_kwargs: asked.append(args))
    path = make_file(agent / "working" / "own.txt")
    settle_night(db, local(newest(path) + 6 * DAY, time(18)))
    assert path.name in notes(db, AGENT, LEAVING)[0] and not asked


def test_a_reader_that_cant_open_its_files_tells_the_person_when_there_is_no_corsia_agent(db, moved):
    settle_night(db, moved)
    [note] = notes(db, AGENT, LEAVING)
    assert note.endswith(f"1). {CANT_OPEN}tell the person; otherwise do nothing.")


def test_a_note_that_sends_its_reader_to_an_agent_with_a_long_name_still_fits():
    named = [item("p" * 300 + str(index)) for index in range(5)]
    counted = [item("own"), item("theirs", agent="A")]
    ask = text.ask_about_unopened("me", "c" * 36, '"' * 200)
    hidden = {entry.path: "secret" for entry in counted}
    note = text.leaving_note(NIGHT, [*named, *counted], timezone.utc, hidden, 2, ask)
    assert len(note) <= NOTE_LINE_LIMIT and note.count(" on or after ") >= 1
    assert note.count(f"{CANT_OPEN}{ask}; otherwise do nothing.") == 2
    name = json.JSONDecoder().raw_decode(ask, len("ask "))[0]
    assert name.endswith("...") and len(text.quoted(name)) <= text.AGENT_NAME_MAX


def test_a_setting_nobody_can_read_counts_own_and_finished_agents_entries_apart(
        db, workspace, agent, owner, monkeypatch):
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
    # The project fence reads the same setting, so who to warn about the worker's file is unknown too.
    [note] = notes(db, AGENT, LEAVING)
    assert note.endswith("If you still need one, find it in your own folder and call keep_file with its path; "
                         "otherwise do nothing.")
    assert "1 of your files or folders was due to leave within 2 days" in note and KEEP not in note
    assert "It could not check which agent to warn about 1 entry due to leave." in notes(db)[-1]
    assert not any(word in seen for word in ("Merger", "payroll", "private") for seen in (note, notes(db)[-1]))
    assert state(db, now)[0] == "ok"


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


def test_a_role_change_withdraws_a_note_that_only_counts_another_agents_files(
        db, warned_early, monkeypatch):
    from tools import project_fence

    def unreadable(*_args, **_kwargs):
        raise sqlite3.OperationalError("private")

    monkeypatch.setattr(project_fence, "fence_for_project", unreadable)
    paths, note, _now = warned_early("worker")
    assert "find it in that agent's folder" in note and str(paths[0]) not in note
    set_corsia_agent(SUCCESSOR, db=db)
    assert not notes(db, OWNER, LEAVING)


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


def item(path, *, agent=None, repository=False, days=0):
    folder = f"/ws/.threads/{agent or 'me'}"
    return text.Leaving(f"{folder}/{path}", DATE + days * DAY, repository, folder, agent)


def test_an_agents_own_note_keeps_its_one_sentence():
    one = text.leaving_note(NIGHT, [item("a")], timezone.utc, {}, 2, ASK)
    assert one == (f"File cleanup, night of {NIGHT}: 1 of your files or folders was due to leave unless kept (dates are "
                   f'this computer\'s local dates): "/ws/.threads/me/a" on or after 2026-12-26. {KEEP}')
    seven = text.leaving_note(NIGHT, [item(f"working/{name}") for name in "abcdefg"], timezone.utc, {}, 2, ASK)
    assert f'; and 2 more, in "/ws/.threads/me/working". {KEEP}' in seven


def test_five_are_named_across_all_agents_repositories_first_and_grouped():
    items = [item("early"), item("late", days=2), item("clone", agent="B", repository=True, days=2),
             item("x", agent="A", days=1), item("y", agent="B", days=1), item("z", agent="C", days=2),
             item("w", agent="C", days=2)]
    note = text.leaving_note(NIGHT, items, timezone.utc, {}, 2, ASK)
    assert note == (
        f"File cleanup, night of {NIGHT}: 7 files or folders, yours and from 3 agents not active now, were due to leave "
        "unless kept (dates are this computer's local dates). "
        f'From "B", not active now: "/ws/.threads/B/clone"{HOLDS} on or after 2026-12-28; '
        '"/ws/.threads/B/y" on or after 2026-12-27. '
        'Yours: "/ws/.threads/me/early" on or after 2026-12-26. '
        'From "A", not active now: "/ws/.threads/A/x" on or after 2026-12-27. '
        'From "C", not active now: "/ws/.threads/C/w" on or after 2026-12-28. '
        'Not named here: 1 more of yours and 1 more from 1 agent not active now, in "/ws/.threads". ' + KEEP)


def test_a_long_name_is_cut_and_a_long_path_never_is():
    long_path = "p" * 900
    items = [item(long_path + str(index), agent='"' * 200) for index in range(3)]
    note = text.leaving_note(NIGHT, items, timezone.utc, {}, 2, ASK)
    assert len(note) <= NOTE_LINE_LIMIT and note.count(long_path) == 1
    name = json.JSONDecoder().raw_decode(note, note.index("From ") + 5)[0]
    assert name.endswith("...") and len(text.quoted(name)) <= text.AGENT_NAME_MAX
    assert f"{text.quoted(items[0].path)} on or after" in note
    too_long = text.leaving_note(NIGHT, [item("p" * 2500)], timezone.utc, {}, 2, ASK)
    assert too_long.endswith("due to leave unless kept, with paths too long to name here.") and "ppp" not in too_long


def test_counted_entries_say_whose_they_are_and_where_to_look():
    items = [item("a"), item("b", agent="A"), item("c", agent="B")]
    note = text.leaving_note(NIGHT, items, timezone.utc, dict.fromkeys(entry.path for entry in items), 3, ASK)
    assert "1 of your files or folders was due to leave within 3 days" in note  # The days come from the caller.
    assert "2 files or folders, from 2 agents not active now, were due to leave within 3 days" in note
    assert "find it in your own folder and" in note and "find it in that agent's folder and" in note
    assert '"' not in note and KEEP not in note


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
            when := (DATE + timedelta(seconds=index)).isoformat(), index == entries - 1, when)

    from core.file_cleanup_warned import find_warnings

    reads: list[bool] = []
    db.set_trace_callback(lambda sql: reads.append(db.in_transaction) if sql.lstrip().upper().startswith("SELECT") else None)
    try:
        warned = find_warnings(db, leaving)
    finally:
        db.set_trace_callback(None)
    assert list(warned.by_reader) == [AGENT] and warned.unwarned == 0
    assert len(reads) < 2 * agents and not any(reads)  # Each agent is read once, not once an entry.

    note = text.leaving_note(NIGHT, warned.by_reader[AGENT], timezone.utc, {}, 2, ASK)
    assert len(note) <= NOTE_LINE_LIMIT and note.count(" on or after ") == 5
    assert "5000 files or folders, from 300 agents not active now, were due to leave" in note
    assert f"4995 more from 300 agents not active now, in {text.quoted(str(workspace / '.threads'))}." in note
    assert note.index(HOLDS) < note.index("item-0000")
