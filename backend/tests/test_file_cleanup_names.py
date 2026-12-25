"""What cleanup's notes name, what they only count, and a night whose notes cannot be written."""

from collections import Counter
from datetime import datetime, time, timezone
import json
import sqlite3

import pytest

from core.file_cleanup_names import counted_only
from jobs import file_cleanup_day as day, file_cleanup_run as run
from prompts.file_cleanup_text import Leaving, corsia_note, leaving_note, quoted
from tests.file_cleanup_helpers import AGENT, DAY, WHEN, agent, db, make_file, newest, workspace  # noqa: F401
from tests.test_file_cleanup_night import local, state, thread
from tests.test_file_cleanup_notes import OWNER, consume, notes, owner, refuse, settle_night  # noqa: F401

LEAVING = "file_cleanup.leaving"
HELD = 'not named here: held in a project set to Local models only ("secret": {})'
UNKNOWN = "not named here: cleanup could not check which projects are set to Local models only"


def local_only(db, project, on):
    db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES (?,?) "
               "ON CONFLICT(project_id) DO UPDATE SET cloud_models_off=excluded.cloud_models_off", (project, int(on)))
    db.commit()


@pytest.fixture
def projects(db, workspace):
    """An ordinary project and one set to Local models only."""
    for name in ("plain", "secret"):
        (workspace / "projects" / name).mkdir(parents=True)
        db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES (?,?,'t','t')", (f"id-{name}", name))
    local_only(db, "id-secret", True)
    return workspace / "projects"


@pytest.mark.parametrize("reader_on_a_local_model", [False, True])
def test_the_projects_setting_alone_decides_what_the_corsia_agent_is_told(
        db, projects, owner, monkeypatch, reader_on_a_local_model):
    db.execute("UPDATE threads SET local_only=? WHERE id=?", (int(reader_on_a_local_model), OWNER))
    db.commit()
    ordinary = make_file(projects / "plain" / "working" / "ordinary.txt")
    hidden = [make_file(projects / "secret" / "working" / name) for name in ("payroll.txt", "merger.txt")]
    for path in (ordinary, *hidden):
        refuse(path, monkeypatch)
    now = local(WHEN)
    for offset in (0, 1):  # Counted again each night, and never "already named".
        settle_night(db, now + offset * DAY)
        note = notes(db)[-1]
        assert f"It could not remove 2 entries, {HELD.format(2)}." in note
        assert "payroll" not in note and "merger" not in note
        assert (quoted(str(ordinary)) in note) is (offset == 0)
        assert ("1 entry it could not remove on earlier nights, already named" in note) is (offset == 1)
        consume(db)
    local_only(db, "id-secret", False)
    settle_night(db, now + 2 * DAY)
    assert all(quoted(str(path)) in notes(db)[-1] for path in hidden)


@pytest.mark.parametrize(("reader_project", "named"), [("id-secret", True), ("id-plain", False), (None, False)])
def test_an_agent_is_told_paths_only_in_its_own_local_only_project(db, projects, owner, reader_project, named):
    thread(db)
    db.execute("UPDATE threads SET project_id=? WHERE id=?", (reader_project, AGENT))
    db.commit()
    path = make_file(projects / "secret" / ".threads" / AGENT / "working" / "payroll.txt")
    settle_night(db, local(newest(path) + 6 * DAY, time(18)))
    [note] = notes(db, AGENT, LEAVING)
    assert (quoted(str(path)) in note) is ("keep_file" in note) is named
    assert (f"1 of your files or folders was due to leave within 2 days, {HELD.format(1)}." in note) is not named


def test_the_corsia_agent_is_never_told_paths_in_a_local_only_project_as_their_maker(db, projects, owner):
    db.execute("UPDATE threads SET project_id='id-secret',local_only=1 WHERE id=?", (OWNER,))
    db.commit()
    path = make_file(projects / "secret" / ".threads" / OWNER / "working" / "payroll.txt")
    settle_night(db, local(newest(path) + 6 * DAY, time(18)))
    [note] = notes(db, OWNER, LEAVING)
    assert HELD.format(1) in note and path.name not in note


def test_a_setting_nobody_can_read_counts_everything_and_the_night_still_ends(db, workspace, agent, owner, monkeypatch):
    from llm import locality

    thread(db)
    stuck = make_file(agent / "working" / "stuck.txt")
    stray = make_file(workspace / "stray.txt")
    in_transaction = []

    def unreadable(*, db):
        in_transaction.append(db.in_transaction)
        raise sqlite3.OperationalError("private")

    refuse(stuck, monkeypatch)
    monkeypatch.setattr(locality, "cloud_off_project_ids", unreadable)
    now = local(newest(stuck) + 6 * DAY, time(18))
    settle_night(db, now)
    [leaving] = notes(db, AGENT, LEAVING)
    assert f"1 of your files or folders was due to leave within 2 days, {UNKNOWN}." in leaving
    settle_night(db, local(WHEN))
    report = notes(db)[-1]
    assert f"It could not remove 1 entry, {UNKNOWN}." in report
    assert f"had 1 entry CORSIA doesn't declare, {UNKNOWN}." in report
    assert not any(name in note for name in (stuck.name, stray.name, "private") for note in (leaving, report))
    assert state(db, WHEN)[0] == "ok" and in_transaction and not any(in_transaction)


def test_a_top_folder_link_into_a_local_only_project_is_counted(db, projects, workspace, owner):
    (workspace / "payroll-link").symlink_to(projects / "secret", target_is_directory=True)
    make_file(workspace / "stray.txt")
    settle_night(db, local(WHEN))
    note = notes(db)[-1]
    assert f"had 1 entry CORSIA doesn't declare, {HELD.format(1)}." in note
    assert "payroll" not in note and quoted("stray.txt") in note


def test_a_repository_counts_as_local_only_when_any_project_that_registers_it_is(db, projects, workspace):
    for name, holders in (("shared", ("id-plain", "id-secret")), ("open", ("id-plain",))):
        (workspace / "repos" / name / ".git").mkdir(parents=True)
        for project in holders:
            db.execute("INSERT INTO project_repo_policies(project_id,repo_name,repo_path,protect_base_checkout) VALUES (?,?,?,0)",
                       (project, name, str(workspace / "repos" / name)))
    db.commit()
    shared, open_ = (str(workspace / "repos" / name / "copy") for name in ("shared", "open"))
    assert counted_only(db, {"stuck": [shared, open_]}).stuck == {shared: "secret"}


def test_a_local_only_project_whose_folder_is_lost_closes_every_folder_no_project_claims(db, projects):
    db.execute("UPDATE projects SET path='../outside' WHERE id='id-secret'")
    db.commit()
    lost, claimed = (str(projects / name / "working" / "a.txt") for name in ("secret", "plain"))
    assert set(counted_only(db, {"stuck": [lost, claimed]}).stuck) == {lost}


def test_counts_name_five_projects_and_both_notes_can_mix_names_and_counts():
    held = Counter({"a": 1, 'b"': 4, "c": 2, "d": 3, "e": 1, "f": 1, "g": 1})
    night = "2026-12-25"
    untold = {"failures": {}, "wanted": {}, "stuck": {"/x": None}, "undeclared": {}}
    note, named = corsia_note(night, untold, Counter(), {},
                              {"wanted": Counter(), "stuck": held, "undeclared": Counter()})
    assert named == [("stuck", "/x")]
    assert 'It could not remove 13 entries, not named here: held in projects set to Local models only ' \
           '("b\\"": 4, "d": 3, "c": 2, "a": 1, "e": 1, and 2 more).' in note
    items = [Leaving(path, datetime(2026, 12, 26, tzinfo=timezone.utc), False, "/own", None) for path in ("/x", "/y", "/z")]
    mixed = leaving_note(night, items, None, {"/x": "a", "/z": "a"}, 2, "tell the person")
    assert '"/y" on or after' in mixed and "2 of your files or folders were due to leave within 2 days, not named" in mixed


def break_notes(monkeypatch, times):
    real, calls = run.write_night_notes, []

    def write(connection, *args):
        calls.append(args)
        if len(calls) <= times:
            connection.execute("INSERT INTO settings(key,value,updated_at) VALUES ('half-written','1','t')")
            raise KeyError("private")
        return real(connection, *args)

    monkeypatch.setattr(run, "write_night_notes", write)
    return calls


def attempts(db):
    return [json.loads(row[0]) for row in db.execute(
        "SELECT attributes FROM outcome_events WHERE event_name='document.file_cleanup.attempted' ORDER BY rowid")]


def test_a_night_whose_notes_fail_is_retried_once_that_day(db, workspace, owner, monkeypatch):
    make_file(workspace / "stray.txt")
    break_notes(monkeypatch, times=1)
    now = local(WHEN)
    run.run_once(db, now)
    status, result = state(db, now)
    assert status == "error" and "its notes could not be written" in result["failure"]
    assert "KeyError" in result["failure"] and "private" not in result["failure"]
    assert run.needs_worker(db, now) and not notes(db)
    assert db.execute("SELECT 1 FROM settings WHERE key='half-written'").fetchone() is None
    run.run_once(db, now)
    assert state(db, now)[0] == "ok" and state(db, now)[1]["notes_written"] and len(notes(db)) == 1
    assert [(event["attempt"], event["result"]) for event in attempts(db)] == [(1, "failed"), (2, "ok")]


def test_a_night_whose_notes_fail_twice_ends_and_the_next_night_runs(db, workspace, owner, monkeypatch):
    make_file(workspace / "stray.txt")
    calls = break_notes(monkeypatch, times=2)
    now = local(WHEN)
    run.run_once(db, now)
    run.run_once(db, now)
    status, result = state(db, now)
    assert (status, result["attempt"], result["notes_written"], len(calls)) == ("ended", 2, False, 2)
    assert not run.needs_worker(db, now)
    run.run_once(db, now)
    assert len(calls) == 2 and [event["result"] for event in attempts(db)] == ["failed", "failed"]
    run.run_once(db, now + DAY)
    night = day.night_label(day.record_key(now.date()))
    told = f"The cleanup of {night} did not finish. Cause, for a problem report: {quoted(result['failure'])}."
    assert quoted("stray.txt") in notes(db)[-1] and told in notes(db)[-1]
    consume(db)
    run.run_once(db, now + 2 * DAY)
    assert told not in notes(db)[-1]


def test_notes_the_app_stopped_before_are_written_before_the_new_night(db, workspace, owner, monkeypatch):
    now, later = local(WHEN), local(WHEN + DAY)
    with monkeypatch.context() as patch:
        patch.setattr(run, "_finish_notes", lambda *_: None)  # The app stopped before the notes.
        run.run_once(db, now)
    assert attempts(db) == []
    written = []
    real = run.write_night_notes
    monkeypatch.setattr(run, "write_night_notes", lambda connection, night, *rest: (
        written.append(night), real(connection, night, *rest)))
    run.run_once(db, later)
    assert written == [day.night_label(day.record_key(at.date())) for at in (now, later)]
    assert state(db, now)[1]["notes_written"] and state(db, later)[0] == "ok"
    assert [event["result"] for event in attempts(db)] == ["ok", "ok"]


def test_the_still_needed_and_failed_night_lines_read_right_for_one_and_for_several():
    empty = {"failures": {}, "wanted": {}, "stuck": {}, "undeclared": {}}
    none = {kind: Counter() for kind in ("wanted", "stuck", "undeclared")}

    def report(untold, withheld):
        return corsia_note("2026-12-25", empty | untold, Counter(), {}, none | withheld)[0]

    assert report({"wanted": {"/h/a": None, "/h/b": None}}, {}) == (
        "File cleanup, night of 2026-12-25: It moved 2 entries aside and could not put them back, for example because "
        "something new has the same name. Treat them as still needed: don't delete them. "
        'They are at "/h/a", "/h/b", and can be moved back under another name.')
    assert report({}, {"wanted": Counter({None: 1})}).endswith(
        f"Treat it as still needed: don't delete it. It is {UNKNOWN}.")
    assert report({"failures": {"2026-12-25": "the disk is full"}}, {}) == (
        "File cleanup, night of 2026-12-25: It failed and its one retry did not finish. It runs again the next night. "
        'Cause, for a problem report: "the disk is full".')
