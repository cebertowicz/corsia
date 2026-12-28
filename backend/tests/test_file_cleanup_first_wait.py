"""The first wait after the cleanup's start: 7 days for a finished helper's files, 14 for all others.

Approved file keep and cleanup design, project owner's decision 2026-12-25.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import sqlite3

import pytest

from core.file_cleanup import run_cleanup
from core.thread_lifecycle import reactivate_retired_worker
from core.thread_lifecycle_keep import KEPT, NOT_KEPT, keep_verdicts
from core.thread_lifecycle_workers import archive_settled_worker, archive_stopped_worker
from infra import config
from jobs import file_cleanup_run as run
from prompts.file_cleanup_text import quoted
from registry.keep_pane import pane_keep_fields
from registry.keep_state import first_wait, keep_state, leave_date, rollout_date
from registry.keep_store import write_keep
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    DAY, MOMENTS, STARTED, at, db, holding_folders, make_file, real_listings, removals, workspace,
)
from tests.test_file_cleanup_night import state, thread
from tests.test_file_cleanup_notes import notes
from tests.test_file_cleanup_start import fresh  # noqa: F401  (fixture)
from tests.test_file_cleanup_whole_life import LEAVING, _midday

HELPER, STARTER = "helper", "starter"
MINUTE = timedelta(minutes=1)
#: The start, a day after every file here was made, so that the first wait alone decides.
START = STARTED + DAY


def add(db, thread_id=HELPER, *, spawned_by=STARTER, **fields):
    thread(db, thread_id)
    for field, value in {"spawned_by": spawned_by, **fields}.items():
        db.execute(f"UPDATE threads SET {field}=? WHERE id=?", (value, thread_id))
    db.commit()


def settled(db):
    add(db)
    assert archive_settled_worker(db, HELPER)
    db.commit()


def stopped(db):
    add(db)
    assert archive_stopped_worker(db, HELPER, why="not needed")
    db.commit()


def started_again(db):
    settled(db)
    assert reactivate_retired_worker(db, HELPER)
    db.commit()


def archived(reason, **fields):
    return lambda db: add(db, lifecycle_state="archived", archived_reason=reason, **fields)


def demote(db, text="Keeps the books"):
    """As a demotion leaves an agent: off the roster and inactive, with its responsibility text unless since cleared.

    The roster writer stores a responsibility given to a thread left disabled as the same row.
    """
    db.execute(
        "UPDATE threads SET agent_enabled=0, agent_responsibility=?, agent_status='inactive' WHERE id=?", (text, HELPER),
    )
    db.commit()


def demoted_after_retiring(db, text="Keeps the books"):
    settled(db)
    demote(db, text)


def stopped_after_demotion(db):
    add(db)
    demote(db)
    assert archive_stopped_worker(db, HELPER, why="not needed")
    db.commit()


KINDS = {
    "a helper whose job settled": (settled, 7),
    "a helper its starter stopped": (stopped, 7),
    "a helper started again": (started_again, 14),
    "a helper still active": (add, 14),
    "a dormant helper": (lambda db: add(db, lifecycle_state="dormant"), 14),
    "a helper the person archived": (archived("user"), 14),
    "a helper archived for no stated reason": (archived(None), 14),
    "a standing agent": (lambda db: add(db, agent_enabled=1), 14),
    "a standing agent archived as settled": (archived("assignment_settled", agent_enabled=1), 14),
    "a retired helper made a standing agent, then demoted": (demoted_after_retiring, 14),
    "a demoted agent its starter then stopped": (stopped_after_demotion, 14),
    "a demoted agent whose responsibility text was cleared": (lambda db: demoted_after_retiring(db, ""), 14),
    "a chat a person opened": (archived("assignment_settled", spawned_by=None), 14),
    "a folder with no thread row": (lambda db: None, 14),
}


@pytest.fixture
def started(db, workspace):
    """An install whose cleanup started at ``START``, with an active agent that starts helpers."""
    db.execute("UPDATE file_cleanup_rollout SET rolled_out_at=?", (START.isoformat(),))
    thread(db, STARTER)
    db.commit()
    return db


def shown(db, path, now) -> datetime:
    """The day the Files list gives."""
    return datetime.fromisoformat(pane_keep_fields(db, {str(path): path}, now)[str(path)][1])


@pytest.mark.parametrize("place", ["top.md", "scratch/draft.md", "working/draft.md"])
@pytest.mark.parametrize("kind", KINDS)
def test_only_a_finished_helpers_files_wait_7_days(started, workspace, kind, place):
    make, days = KINDS[kind]
    make(started)
    entry = make_file(workspace / ".threads" / HELPER / place)
    leaves = START + days * DAY

    assert shown(started, entry, START) == leaves
    assert leave_date(keep_state(entry, started, START), started, START)[0] == leaves
    for moment in (START + 7 * DAY - MINUTE, START + 7 * DAY + MINUTE, START + 14 * DAY - MINUTE):
        run_cleanup(started, now=moment)
        assert entry.exists() is (moment < leaves)
    run_cleanup(started, now=START + 14 * DAY + MINUTE)
    assert removals(started) == [str(entry)] and not entry.exists()


def test_a_shared_working_folder_waits_14_days_though_only_finished_helpers_are_left(started, workspace):
    settled(started)
    entry = make_file(workspace / "working" / "draft.md")
    run_cleanup(started, now=START + 14 * DAY - MINUTE)
    assert entry.exists() and shown(started, entry, START) == START + 14 * DAY
    run_cleanup(started, now=START + 14 * DAY + MINUTE)
    assert removals(started) == [str(entry)]


def test_a_change_after_the_start_still_gives_7_days_from_it(started, workspace):
    settled(started)
    started.execute("UPDATE file_cleanup_rollout SET rolled_out_at=?", ((STARTED - 5 * DAY).isoformat(),))
    started.commit()
    entry = make_file(workspace / ".threads" / HELPER / "working" / "new.md")
    changed = keep_state(entry, started, STARTED)["last_change"]
    assert shown(started, entry, STARTED) == changed + 7 * DAY


def test_threads_that_cannot_be_read_wait_14_days(started, workspace):
    settled(started)
    entry = make_file(workspace / ".threads" / HELPER / "working" / "draft.md")

    class NoThreads:
        """This connection, but every read of threads fails."""

        def execute(self, sql, *args):
            if "FROM threads" in sql:
                raise sqlite3.OperationalError("disk I/O error")
            return started.execute(sql, *args)

    assert first_wait(started, [entry]).ends(entry) == START + 7 * DAY
    assert first_wait(NoThreads(), [entry]).ends(entry) == START + 14 * DAY


def test_a_batch_reads_the_threads_once(started, workspace):
    entries = []
    for number in range(30):
        add(started, f"helper-{number}")
        archive_settled_worker(started, f"helper-{number}")
        entries += [make_file(workspace / ".threads" / f"helper-{number}" / "working" / name) for name in ("a", "b")]
    started.commit()
    seen: list[str] = []
    started.set_trace_callback(seen.append)
    try:
        fields = pane_keep_fields(started, {str(path): path for path in entries}, START)
        in_list = sum("archived_reason" in sql for sql in seen)
        seen.clear()
        keep_verdicts(started, config.WORKSPACE, START, entries)
        in_reader = sum("archived_reason" in sql for sql in seen)
    finally:
        started.set_trace_callback(None)
    assert {leave for _kept, leave in fields.values()} == {(START + 7 * DAY).isoformat()}
    assert (in_list, in_reader) == (1, 1)


def test_the_older_deleters_reader_uses_the_same_wait_for_a_keep_that_has_run_out(started, workspace, monkeypatch):
    from registry import keep_state as reader

    settled(started)
    add(started, "other")
    entries = [make_file(workspace / ".threads" / name / "working" / "draft.md") for name in (HELPER, "other")]
    for entry in entries:
        write_keep(entry, kind="agent", by_id=None, source="manual", db=started, at=(START - 100 * DAY).isoformat())
    real = reader.keep_state
    monkeypatch.setattr(reader, "keep_state", lambda *args, **kwargs: {
        **real(*args, **kwargs), "last_change": START - 100 * DAY})
    assert [keep_verdicts(started, config.WORKSPACE, START + days * DAY, entries)[entry]
            for days in (6, 8, 15) for entry in entries] == [KEPT, KEPT, NOT_KEPT, KEPT, NOT_KEPT, NOT_KEPT]


@pytest.mark.parametrize("moment", MOMENTS)
def test_a_helper_started_again_during_the_run_keeps_its_files(started, workspace, at, moment):
    settled(started)
    entry = make_file(workspace / ".threads" / HELPER / "working" / "draft.md")

    def start_again():
        assert reactivate_retired_worker(started, HELPER)
        started.commit()

    ran = at(moment, start_again)
    run_cleanup(started, now=START + 8 * DAY)
    assert ran and entry.read_text() == "work" and removals(started) == [] and holding_folders(workspace) == []


def nights(db, started_at, first, last, *, before=None):
    """Run each night; return what each told the starter and the helper, and what left."""
    told, left = {}, {}
    for night in range(first, last + 1):
        for action in (before or {}).get(night, ()):
            action()
        now = started_at + night * DAY + timedelta(hours=1)
        said = {name: len(notes(db, name, LEAVING)) for name in (STARTER, HELPER)}
        gone = len(removals(db))
        run.run_once(db, now)
        assert state(db, now)[0] == "ok"
        for name, count in said.items():
            if new := notes(db, name, LEAVING)[count:]:
                told[night, name] = "\n".join(new)
        if new := removals(db)[gone:]:
            left[night] = new
    return told, left


@pytest.mark.usefixtures("real_listings")
def test_a_finished_helpers_files_leave_on_day_7_after_its_starter_was_told_twice(fresh, workspace):
    thread(fresh, STARTER)
    settled(fresh)
    theirs = make_file(workspace / ".threads" / HELPER / "scratch" / "old.md")
    own = make_file(workspace / ".threads" / STARTER / "scratch" / "own.md")
    begun = _midday()
    run.run_once(fresh, begun, everything=True)
    began = datetime.fromisoformat(rollout_date(fresh))

    told, left = nights(fresh, begun, 1, 15)

    assert left == {7: [str(theirs)], 14: [str(own)]}
    assert set(told) == {(5, STARTER), (6, STARTER), (12, STARTER), (13, STARTER)}
    assert all((quoted(str(theirs)) in note) is (night < 7) for (night, _name), note in told.items())
    listed = state(fresh, begun + 5 * DAY)[1]["leaving"][HELPER][str(theirs)]
    assert datetime.fromisoformat(listed[0]) == began + 7 * DAY


@pytest.mark.usefixtures("real_listings")
def test_the_files_list_and_the_night_give_the_same_day(fresh, workspace):
    thread(fresh, STARTER)
    settled(fresh)
    entry = make_file(workspace / ".threads" / HELPER / "scratch" / "old.md")
    begun = _midday()
    run.run_once(fresh, begun, everything=True)
    nights(fresh, begun, 1, 5)
    listed = state(fresh, begun + 5 * DAY)[1]["leaving"][HELPER][str(entry)]
    assert shown(fresh, entry, begun + 5 * DAY) == datetime.fromisoformat(listed[0])


@pytest.mark.usefixtures("real_listings")
def test_a_helper_that_finishes_on_day_10_still_gets_its_two_nights(fresh, workspace):
    thread(fresh, STARTER)
    add(fresh)
    entry = make_file(workspace / ".threads" / HELPER / "scratch" / "old.md")
    begun = _midday()
    run.run_once(fresh, begun, everything=True)

    def finish():
        assert archive_settled_worker(fresh, HELPER)
        fresh.commit()

    told, left = nights(fresh, begun, 1, 13, before={10: [finish]})

    assert set(told) == {(10, STARTER), (11, STARTER)} and left == {12: [str(entry)]}
    assert all(quoted(str(entry)) in note for note in told.values())


@pytest.mark.usefixtures("real_listings")
def test_a_helper_started_again_after_its_warning_is_back_at_14_days(fresh, workspace):
    thread(fresh, STARTER)
    settled(fresh)
    entry = make_file(workspace / ".threads" / HELPER / "scratch" / "old.md")
    begun = _midday()
    run.run_once(fresh, begun, everything=True)

    def start_again():
        assert reactivate_retired_worker(fresh, HELPER)
        fresh.commit()

    told, left = nights(fresh, begun, 1, 14, before={7: [start_again]})

    assert left == {14: [str(entry)]}
    assert set(told) == {(5, STARTER), (6, STARTER), (12, HELPER), (13, HELPER)}
