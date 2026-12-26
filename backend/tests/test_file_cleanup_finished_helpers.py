"""The start with finished helpers' files only: what it covers, what it leaves alone, and the later full start.

Approved file keep and cleanup design, project owner's decision 2026-12-25.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import sqlite3

import pytest

from core import file_cleanup_start as starter
from core.file_cleanup import run_cleanup
from core.file_cleanup_state import HELPERS_ACTIVATED, STATE_KEY, activate, load_state
from core.thread_lifecycle import reactivate_retired_worker
from core.thread_lifecycle_keep import keep_verdicts
from core.thread_lifecycle_workers import archive_settled_worker
from infra import config
from infra.conductor import set_project_conductor
from jobs import file_cleanup_job as job, file_cleanup_run as run
from prompts.file_cleanup_text import quoted
from registry.holding import holding_instant, holding_name
from registry.keep_pane import pane_keep_fields
from registry.keep_removals import removed_for_thread
from registry.keep_state import first_wait, rollout_date
from registry.keep_store import write_resolved_keep
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, DAY, MOMENTS, agent, at, db, holding_folders, make_file, make_folder, real_listings, register, removals, state_of,
    workspace,
)
from tests.test_file_cleanup_first_wait import HELPER, KINDS, STARTER, add, nights, settled
from tests.test_file_cleanup_names import break_notes, projects  # noqa: F401  (fixture)
from tests.test_file_cleanup_night import state, thread
from tests.test_file_cleanup_notes import OWNER, notes, owner, refuse  # noqa: F401  (fixture)
from tests.test_file_cleanup_start import fresh, keeps, marked, started_record, stopped_records  # noqa: F401
from tests.test_file_cleanup_whole_life import LEAVING, _midday
from tools.keep_file import INVENTORY_UNAVAILABLE, NO_ROLLOUT, keep_file

FINISHED = ("a helper whose job settled", "a helper its starter stopped")


@pytest.fixture
def begun(fresh, workspace):  # noqa: F811
    """A finished helper with one old file, its active starter, and the moment the cleanup will start."""
    thread(fresh, STARTER)
    settled(fresh)
    return _midday()


def helpers_file(workspace, name="old.md"):  # noqa: F811
    return make_file(workspace / ".threads" / HELPER / "scratch" / name)


def keep(path, caller=STARTER):
    return keep_file(str(path), workspace=config.WORKSPACE, allowed_dir=None, thread_id=caller)


# --- the whole life ----------------------------------------------------------------


@pytest.mark.usefixtures("real_listings")
def test_only_the_finished_helpers_file_leaves(fresh, workspace, agent, begun):  # noqa: F811
    thread(fresh)
    add(fresh, "at-work")
    theirs = helpers_file(workspace)
    record = register(fresh, theirs, HELPER)
    others = [make_file(agent / "scratch" / "older.md"), make_file(workspace / ".threads" / "at-work" / "working" / "a"),
              make_file(workspace / "working" / "shared.md"), make_file(workspace / "stray.txt")]
    run.run_once(fresh, begun)

    told, left = nights(fresh, begun, 1, 20)

    assert left == {7: [str(theirs)]} and not theirs.exists() and holding_folders(workspace) == []
    assert set(told) == {(5, STARTER), (6, STARTER)}
    assert all(quoted(str(theirs)) in note for note in told.values())
    assert all(path.exists() for path in others) and notes(fresh, AGENT, LEAVING) == []
    assert str(theirs) in {row["path"] for row in removed_for_thread(fresh, HELPER, begun + 8 * DAY)}
    assert state_of(fresh, record) == "tombstone"


@pytest.mark.usefixtures("real_listings")
def test_a_later_start_for_everything_moves_no_helpers_date_and_gives_the_rest_14_days(
        fresh, workspace, agent, begun):  # noqa: F811
    thread(fresh)
    theirs, own = helpers_file(workspace), make_file(agent / "scratch" / "older.md")
    shared = make_file(workspace / "working" / "shared.md")
    run.run_once(fresh, begun)
    first = load_state(fresh)[HELPERS_ACTIVATED]
    told, left = nights(fresh, begun, 1, 3)
    assert (told, left) == ({}, {})

    second = begun + 4 * DAY
    run.run_once(fresh, second, everything=True)

    assert state(fresh, second)[0] == "ok"  # The second start holds up no night.
    assert load_state(fresh)[HELPERS_ACTIVATED] == first
    assert datetime.fromisoformat(rollout_date(fresh)) == second
    told, left = nights(fresh, begun, 5, 19)
    assert {night: set(paths) for night, paths in left.items()} == {7: {str(theirs)}, 18: {str(own), str(shared)}}
    assert set(told) == {(5, STARTER), (6, STARTER)}
    assert len(notes(fresh, AGENT, LEAVING)) == 2


@pytest.mark.usefixtures("real_listings")
@pytest.mark.parametrize("place", ["clone/.git/HEAD", "project/deep/clone/.git/HEAD"])
def test_a_folder_with_a_separate_clone_stays_and_nobody_is_warned_of_it(fresh, workspace, begun, place):  # noqa: F811
    """No registered repository lists it, so only the walk can tell that it may hold unsaved work."""
    make_file(workspace / ".threads" / HELPER / "scratch" / place)
    unsaved = helpers_file(workspace, f"{place.split('/')[0]}/unsaved.md")
    plain = helpers_file(workspace)
    run.run_once(fresh, begun)

    told, left = nights(fresh, begun, 1, 30)

    assert left == {7: [str(plain)]} and unsaved.read_text() == "work"
    assert all(str(unsaved.parent) not in note for note in told.values())
    assert state(fresh, begun + 30 * DAY)[1]["repository_held"] == 1


# --- which start, and its own date --------------------------------------------------


def test_the_nightly_job_starts_with_finished_helpers_only(fresh, workspace, monkeypatch):  # noqa: F811
    from infra import agent_pool_child

    monkeypatch.setattr(agent_pool_child, "lower_priority", lambda: "lowered")
    monkeypatch.setattr(job.sys, "argv", ["file_cleanup_job"])
    before = rollout_date(fresh)

    assert job.main() == 0

    assert set(load_state(fresh)) == {HELPERS_ACTIVATED} and rollout_date(fresh) == before
    assert started_record(fresh)["covers"] == "finished_helpers"


def test_a_second_start_changes_nothing_and_each_start_has_its_own_record(fresh, begun):  # noqa: F811
    run.run_once(fresh, begun)
    first = load_state(fresh)[HELPERS_ACTIVATED]
    assert starter.start(fresh, begun + DAY) is False and load_state(fresh) == {HELPERS_ACTIVATED: first}
    assert starter.start(fresh, begun + DAY, everything=True) is True
    assert starter.start(fresh, begun + 2 * DAY, everything=True) is False
    recorded = [json.loads(row[0])["covers"] for row in fresh.execute(
        "SELECT attributes FROM outcome_events WHERE event_name='document.file_cleanup.started' ORDER BY rowid")]
    assert recorded == ["finished_helpers", "everything"]


def test_the_first_wait_needs_both_dates(fresh, workspace, begun):  # noqa: F811
    entry = helpers_file(workspace)
    own = make_file(workspace / ".threads" / STARTER / "scratch" / "own.md")
    rollout = datetime.fromisoformat(rollout_date(fresh))
    assert first_wait(fresh, [entry]).ends(entry) == rollout + 14 * DAY  # Before any start.
    activate(fresh, begun)
    wait = first_wait(fresh, [entry, own])
    assert (wait.ends(entry), wait.ends(own)) == (begun + 7 * DAY, rollout + 14 * DAY)
    assert (wait.covers(HELPER), wait.covers(STARTER), wait.covers(None)) == (True, False, False)
    activate(fresh, begun + 30 * DAY, everything=True)
    wait = first_wait(fresh, [entry, own])
    assert (wait.ends(entry), wait.ends(own)) == (begun + 7 * DAY, begun + 44 * DAY)
    assert wait.covers(HELPER) and wait.covers(STARTER) and wait.covers(None)


# --- what a night covers --------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_a_night_covers_a_finished_helpers_folder_and_no_other(fresh, workspace, kind):  # noqa: F811
    thread(fresh, STARTER)
    KINDS[kind][0](fresh)
    entries = [make_file(workspace / ".threads" / HELPER / place) for place in ("top.md", "scratch/a.md", "working/a.md")]
    shared = make_file(workspace / "working" / "shared.md")
    begun = _midday()
    run.run_once(fresh, begun)

    told, _left = nights(fresh, begun, 1, 20)

    covered = kind in FINISHED
    assert set(removals(fresh)) == ({str(path) for path in entries} if covered else set())
    assert all(path.exists() is not covered for path in entries) and shared.exists()
    assert bool(told) is covered


@pytest.mark.parametrize("moment", MOMENTS)
def test_a_helper_started_again_after_the_listing_keeps_its_files(
        fresh, workspace, begun, at, moment):  # noqa: F811
    entry = helpers_file(workspace)
    run.run_once(fresh, begun)

    def start_again():
        assert reactivate_retired_worker(fresh, HELPER)
        fresh.commit()

    ran = at(moment, start_again)
    now = begun + 8 * DAY
    run.run_once(fresh, now)
    assert ran and state(fresh, now)[0] == "ok"
    assert entry.read_text() == "work" and removals(fresh) == [] and holding_folders(workspace) == []


@pytest.mark.usefixtures("real_listings")
def test_a_helper_started_again_after_its_warning_is_covered_no_more(fresh, workspace, begun):  # noqa: F811
    entry = helpers_file(workspace)
    run.run_once(fresh, begun)

    def start_again():
        assert reactivate_retired_worker(fresh, HELPER)
        fresh.commit()

    told, left = nights(fresh, begun, 1, 20, before={7: [start_again]})
    assert set(told) == {(5, STARTER), (6, STARTER)} and left == {} and entry.exists()


def test_a_night_that_cannot_tell_whose_files_are_covered_removes_nothing(
        fresh, workspace, begun, monkeypatch):  # noqa: F811
    from core import thread_lifecycle_workers

    entry = helpers_file(workspace)
    run.run_once(fresh, begun)
    now = begun + 8 * DAY
    with monkeypatch.context() as patch:
        patch.setattr(thread_lifecycle_workers, "RETIRED_WORKER", "no_such_column=1")
        run.run_once(fresh, now)
    assert state(fresh, now)[1]["failure"] and entry.exists() and removals(fresh) == []


# --- links ------------------------------------------------------------------------------


@pytest.mark.usefixtures("real_listings")
def test_links_stay_and_are_in_no_note(fresh, workspace, agent, begun, owner):  # noqa: F811
    leads_to = {"outside": make_folder(workspace / "elsewhere"), "nothing": workspace / "gone",
                "beside": helpers_file(workspace), "another": make_file(agent / "scratch" / "theirs.md")}
    home = workspace / ".threads" / HELPER / "scratch"
    links = {name: home / f"link-to-{name}" for name in leads_to}
    for name, link in links.items():
        link.symlink_to(leads_to[name])
    run.run_once(fresh, begun)

    told, left = nights(fresh, begun, 1, 20)

    assert left == {7: [str(leads_to["beside"])]} and all(link.is_symlink() for link in links.values())
    assert told and not any("link-to-" in note for note in (*told.values(), *notes(fresh)))


@pytest.mark.parametrize("moment", ["before the second walk", "after the second walk", "before the move"])
def test_an_entry_that_became_a_link_since_it_was_listed_stays(fresh, workspace, begun, at, moment):  # noqa: F811
    entry, target = helpers_file(workspace), make_folder(workspace / "elsewhere")
    run.run_once(fresh, begun)

    def swap():
        entry.unlink()
        entry.symlink_to(target, target_is_directory=True)

    ran = at(moment, swap)
    run.run_once(fresh, begun + 8 * DAY)
    assert ran and entry.is_symlink() and removals(fresh) == [] and holding_folders(workspace) == []
    assert (target / "top.txt").exists()


@pytest.mark.parametrize("recorded", [False, True])
def test_a_link_already_in_a_holding_folder_is_settled(fresh, workspace, begun, recorded):  # noqa: F811
    target, area = make_folder(workspace / "elsewhere"), helpers_file(workspace).parent
    run.run_once(fresh, begun)
    link, now = area / "shortcut", begun + DAY
    holding = area / holding_name(now)
    holding.mkdir()
    (holding / link.name).symlink_to(target, target_is_directory=True)
    if recorded:
        fresh.execute("INSERT INTO file_removals(path,removed_at,is_folder) VALUES (?,?,0)",
                      (str(link), holding_instant(holding.name).isoformat()))
        fresh.commit()

    run.run_once(fresh, now)

    assert link.is_symlink() is not recorded and holding_folders(workspace) == []
    assert (target / "top.txt").exists()


# --- dates people see ---------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_the_start_moves_no_date_of_a_file_it_does_not_cover(fresh, workspace, kind):  # noqa: F811
    thread(fresh, STARTER)
    KINDS[kind][0](fresh)
    entry = helpers_file(workspace)
    begun = _midday()

    def seen():
        shown = pane_keep_fields(fresh, {str(entry): entry}, begun)
        purge = [keep_verdicts(fresh, config.WORKSPACE, begun + days * DAY, [entry]) for days in (1, 6, 8, 30)]
        return shown, purge

    before = seen()
    run.run_once(fresh, begun)
    after = seen()
    if kind in FINISHED:
        assert datetime.fromisoformat(after[0][str(entry)][1]) >= begun + 7 * DAY
    else:
        assert after == before


def test_keep_answers_as_before_for_a_file_that_is_not_covered(fresh, workspace, begun, monkeypatch):  # noqa: F811
    from tools import sandbox_config

    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [workspace])
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RO", [])
    own = make_file(workspace / ".threads" / STARTER / "scratch" / "own.md")

    def answer():
        kept_until = datetime.fromisoformat(json.loads(keep(own))["leave_date"])
        kept_at = datetime.fromisoformat(fresh.execute("SELECT kept_at FROM file_keeps").fetchone()[0])
        fresh.execute("DELETE FROM file_keeps")
        fresh.commit()
        return kept_until - kept_at

    before = answer()
    run.run_once(fresh, begun)
    assert answer() == before == 90 * DAY


# --- marking ----------------------------------------------------------------------------------


def test_what_is_pointed_to_is_marked_in_every_folder(fresh, workspace, agent, begun):  # noqa: F811
    thread(fresh)
    named = {str(helpers_file(workspace, "named.md")), str(make_file(agent / "scratch" / "named.md"))}
    make_file(workspace / "shared" / "page.md",
              f"See .threads/{HELPER}/scratch/named.md and .threads/{AGENT}/scratch/named.md")
    promised = make_file(agent / "scratch" / "promised.md")
    write_resolved_keep(str(promised), kind="agent", by_id=AGENT, source="manual", db=fresh, at=begun.isoformat())

    run.run_once(fresh, begun)

    assert marked(fresh) == named and str(agent / "scratch") in keeps(fresh)


# --- notes ---------------------------------------------------------------------------------------


def test_the_report_is_about_covered_folders_only(
        fresh, workspace, agent, begun, owner, monkeypatch):  # noqa: F811
    thread(fresh)
    stuck = helpers_file(workspace, "stuck.md")
    make_file(workspace / "stray.txt")
    closed = [make_file(agent / "scratch" / "own.md").parent, make_file(workspace / "working" / "a.md").parent]
    run.run_once(fresh, begun)
    for folder in closed:
        folder.chmod(0)
    refuse(stuck, monkeypatch)
    now = begun + 8 * DAY
    try:
        run.run_once(fresh, now)
        [report] = notes(fresh)
        assert quoted(str(stuck)) in report and "stray.txt" not in report
        assert not any(str(folder) in report for folder in closed)
        result = state(fresh, now)[1]
        assert (result["refused"], result["unchecked_paths"]) == (1, []) and "undeclared" not in result
        run.run_once(fresh, now + DAY, everything=True)
        assert state(fresh, now + DAY)[1]["undeclared"] == ["stray.txt"]
        assert set(state(fresh, now + DAY)[1]["unchecked_paths"]) == set(map(str, closed))
        assert "stray.txt" in notes(fresh)[-1]
    finally:
        for folder in closed:
            folder.chmod(0o755)


def test_a_covered_folder_that_cannot_be_read_is_reported(fresh, workspace, begun, owner):  # noqa: F811
    folder = helpers_file(workspace).parent
    run.run_once(fresh, begun)
    folder.chmod(0)
    try:
        now = begun + 8 * DAY
        run.run_once(fresh, now)
        assert set(state(fresh, now)[1]["unchecked_paths"]) == {str(folder)}
    finally:
        folder.chmod(0o755)


# --- when Keep can't answer ------------------------------------------------------------------------


def lose(db, what):  # noqa: F811
    """Break what ``keep_file`` needs; return what mends it and the answer it gives."""
    if what == "the project list":
        db.execute("ALTER TABLE projects RENAME TO projects_away")
        return ["ALTER TABLE projects_away RENAME TO projects"], INVENTORY_UNAVAILABLE
    stored = rollout_date(db)
    if what == "no rollout date":
        db.execute("DELETE FROM file_cleanup_rollout")
    else:
        db.execute("UPDATE file_cleanup_rollout SET rolled_out_at='soon'")
    return ["DELETE FROM file_cleanup_rollout",
            f"INSERT INTO file_cleanup_rollout(singleton, rolled_out_at) VALUES (1, '{stored}')"], None


def test_when_keep_cannot_read_the_inventory_the_start_is_put_off(fresh, workspace, begun):  # noqa: F811
    entry = helpers_file(workspace)
    mend, answer = lose(fresh, "the project list")
    assert keep(entry) == answer.format(path=entry)
    run.run_once(fresh, begun)
    assert load_state(fresh) == {}
    assert stopped_records(fresh) == [{"covers": "finished_helpers", "reason": "inventory"}]
    for statement in mend:
        fresh.execute(statement)
    fresh.commit()
    run.run_once(fresh, begun + timedelta(hours=1))
    assert set(load_state(fresh)) == {HELPERS_ACTIVATED} and entry.exists()


@pytest.mark.parametrize("what", ["the project list", "no rollout date", "a rollout date that is none"])
def test_while_keep_cannot_answer_a_night_removes_nothing(fresh, workspace, begun, what):  # noqa: F811
    entry = helpers_file(workspace)
    run.run_once(fresh, begun)
    mend, answer = lose(fresh, what)
    fresh.commit()
    said = keep(entry)
    assert said.startswith("Error:") or "could not be read" in said
    if answer is not None:
        assert said == answer.format(path=entry)
    elif what == "no rollout date":
        assert said == NO_ROLLOUT
    fresh.execute("DELETE FROM file_keeps")  # Only the lost answer may hold the file.
    fresh.commit()
    now = begun + 8 * DAY
    run.run_once(fresh, now)
    assert entry.exists() and removals(fresh) == [] and state(fresh, now)[1]["failure"]
    for statement in mend:
        fresh.execute(statement)
    fresh.commit()
    run.run_once(fresh, now + DAY)
    assert removals(fresh) == [str(entry)]


@pytest.mark.parametrize("stored", ["{", "[]", f'{{"{HELPERS_ACTIVATED}": 7}}', f'{{"{HELPERS_ACTIVATED}": "soon"}}'])
def test_a_start_that_cannot_be_read_allows_no_removal(fresh, workspace, begun, stored):  # noqa: F811
    entry = helpers_file(workspace)
    fresh.execute("INSERT INTO settings(key,value,updated_at) VALUES (?,?,'t')", (STATE_KEY, stored))
    fresh.commit()
    report = run_cleanup(fresh, now=begun + 30 * DAY)
    assert report.removed == [] and entry.exists()


# --- a listing counts only when someone was told ---------------------------------------------------------


@pytest.mark.usefixtures("real_listings")
def test_a_file_nobody_could_be_told_of_stays_until_someone_is(fresh, workspace):  # noqa: F811
    settled(fresh)  # Its starter has no thread, and there is no CORSIA agent.
    entry = helpers_file(workspace)
    begun = _midday()
    run.run_once(fresh, begun)

    told, left = nights(fresh, begun, 1, 20)
    assert (told, left) == ({}, {}) and entry.exists()

    thread(fresh, STARTER)
    told, left = nights(fresh, begun, 21, 24)
    assert set(told) == {(21, STARTER), (22, STARTER)} and left == {23: [str(entry)]}
    assert all(quoted(str(entry)) in note for note in told.values())


# --- nobody to warn ---------------------------------------------------------------


@pytest.mark.usefixtures("real_listings")
@pytest.mark.parametrize("gone", ["DELETE FROM threads WHERE id=?",
                                  "UPDATE threads SET lifecycle_state='archived' WHERE id=?"])
def test_a_corsia_agent_that_is_gone_is_told_nothing_and_the_notes_are_sorted_once(
        fresh, workspace, owner, monkeypatch, gone):  # noqa: F811
    """The designation still names its thread, and nobody else is above the finished helper."""
    settled(fresh)
    fresh.execute(gone, (OWNER,))
    fresh.commit()
    entry, begun = helpers_file(workspace), _midday()
    run.run_once(fresh, begun)
    same, still_sorted = [], run.still_sorted
    # One answer for each sort. The night goes on whatever it is, so that a wrong one can't hold up this test.
    monkeypatch.setattr(run, "still_sorted", lambda *args: same.append(still_sorted(*args)) or True)

    told, left = nights(fresh, begun, 1, 10)

    assert same == [True] * 10
    assert (told, left) == ({}, {}) and entry.exists() and notes(fresh, OWNER, LEAVING) == []


@pytest.mark.usefixtures("real_listings")
def test_a_finished_nights_record_keeps_only_what_an_agent_was_told_of(
        fresh, workspace, begun, owner, monkeypatch):  # noqa: F811
    """The CORSIA agent is not active, so nobody is above the second helper."""
    add(fresh, "other", spawned_by=None)
    fresh.execute("UPDATE threads SET spawned_by='nobody' WHERE id='other'")
    assert archive_settled_worker(fresh, "other")
    fresh.execute("UPDATE threads SET lifecycle_state='archived' WHERE id=?", (OWNER,))
    fresh.commit()
    told_of, untold = helpers_file(workspace), make_file(workspace / ".threads" / "other" / "scratch" / "old.md")
    run.run_once(fresh, begun)
    nights(fresh, begun, 1, 4)

    both, one = {HELPER: {str(told_of)}, "other": {str(untold)}}, {HELPER: {str(told_of)}}

    def listed(night):
        status, result = state(fresh, begun + night * DAY)
        return status, {owner: set(items) for owner, items in result["leaving"].items()}

    with monkeypatch.context() as patch:  # A night whose notes could not be written yet still has the whole list.
        break_notes(patch, times=1)
        run.run_once(fresh, begun + 5 * DAY + timedelta(hours=1))
        assert listed(5) == ("error", both)
    seen, find_warnings = [], run.find_warnings
    monkeypatch.setattr(run, "find_warnings", lambda db, leaving: seen.append(
        {owner: set(items) for owner, items in leaving.items()}) or find_warnings(db, leaving))
    _told, left = nights(fresh, begun, 5, 8)

    assert seen == [both, both, {"other": {str(untold)}}, {"other": {str(untold)}}]
    assert [listed(night) for night in (5, 6, 7, 8)] == [("ok", one), ("ok", one), ("ok", {}), ("ok", {})]
    assert left == {7: [str(told_of)]} and untold.exists()
    reports = notes(fresh, OWNER)
    assert len(reports) == 4
    assert all("It left 1 entry in place that was due to leave, because it found no agent to warn." in note
               for note in reports)


@pytest.fixture
def local_helpers_file(fresh, projects, owner):  # noqa: F811
    """A finished helper's file in a project set to Local models only, its starter not active."""
    for name in (STARTER, "conductor"):
        thread(fresh, name)
    add(fresh)
    fresh.execute("UPDATE threads SET project_id='id-secret' WHERE id IN (?,?,'conductor')", (HELPER, STARTER))
    fresh.execute("UPDATE threads SET lifecycle_state='archived' WHERE id=?", (STARTER,))
    assert archive_settled_worker(fresh, HELPER)
    fresh.commit()
    return make_file(projects / "secret" / ".threads" / HELPER / "scratch" / "payroll.txt")


@pytest.mark.usefixtures("real_listings")
@pytest.mark.parametrize("kept", [False, True])
def test_in_a_local_only_project_a_file_waits_for_an_agent_that_may_keep_it(
        fresh, local_helpers_file, kept):  # noqa: F811
    entry, begun = local_helpers_file, _midday()
    run.run_once(fresh, begun)

    told, left = nights(fresh, begun, 1, 20)
    assert (told, left) == ({}, {}) and entry.exists()
    assert notes(fresh, "conductor", LEAVING) == notes(fresh, OWNER, LEAVING) == []

    assert set_project_conductor("id-secret", "conductor", db=fresh)
    _told, left = nights(fresh, begun, 21, 22)
    said = notes(fresh, "conductor", LEAVING)
    assert left == {} and len(said) == 2 and all(quoted(str(entry)) in note for note in said)
    assert notes(fresh, OWNER, LEAVING) == []
    if kept:
        assert json.loads(keep(entry, "conductor"))["entry"] == str(entry)
    _told, left = nights(fresh, begun, 23, 26)
    assert left == ({} if kept else {23: [str(entry)]}) and entry.exists() is kept


@pytest.mark.usefixtures("real_listings")
def test_a_file_nobody_can_be_told_of_is_reported_and_leaves_only_after_two_nights_warning(
        fresh, projects, owner):  # noqa: F811
    """The maker's starter has finished too, and the CORSIA agent may not open the project's folders."""
    thread(fresh, STARTER)
    add(fresh)
    fresh.execute("UPDATE threads SET project_id='id-secret' WHERE id IN (?,?)", (HELPER, STARTER))
    fresh.execute("UPDATE threads SET lifecycle_state='archived' WHERE id=?", (STARTER,))
    assert archive_settled_worker(fresh, HELPER)
    fresh.commit()
    begun = _midday()
    entry = make_file(projects / "secret" / ".threads" / HELPER / "scratch" / "payroll.txt")
    run.run_once(fresh, begun)

    for night in range(1, 12):
        _told, left = nights(fresh, begun, night, night)
        reports = " ".join(notes(fresh, OWNER))
        assert left == {} and entry.exists() and entry.name not in reports
        assert ("It left 1 entry in place that was due to leave, because it found no agent to warn." in reports) is (night >= 5)

    fresh.execute("UPDATE threads SET lifecycle_state='active' WHERE id=?", (STARTER,))
    fresh.commit()
    told, left = nights(fresh, begun, 12, 13)
    assert set(told) == {(12, STARTER), (13, STARTER)} and left == {} and entry.exists()
    told, left = nights(fresh, begun, 14, 14)
    assert left == {14: [str(entry)]} and not entry.exists()
