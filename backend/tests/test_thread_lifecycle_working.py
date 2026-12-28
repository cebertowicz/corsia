"""The older ``working/`` trim beside the nightly file cleanup: what it still takes, and when it ends.

Real change times throughout: the clock given to the trim is what moves.
Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path

import pytest

from core import thread_lifecycle_trims as trims
from core.file_cleanup_state import STATE_KEY, activate
from core.thread_lifecycle import LifecycleConfig, RetentionReport, reactivate_retired_worker
from core.thread_lifecycle_workers import archive_settled_worker
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, DAY, SECOND, agent, db, make_file, make_folder, register, state_of, workspace,
)
from tests.test_file_cleanup_night import thread

MANY = LifecycleConfig(working_ttl_days=7)
OLD = datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def lane(db, agent):  # noqa: F811
    """An agent whose install has not started the cleanup."""
    db.execute("DELETE FROM settings WHERE key=?", (STATE_KEY,))
    db.commit()
    thread(db)
    return agent / "working"


def sweep(db, workspace: Path, now: datetime) -> RetentionReport:  # noqa: F811
    """Every trim of the nightly retention run, as it runs them."""
    report = RetentionReport()
    trims.run_trims(db, now, MANY, workspace, report)
    return report


def start(db) -> datetime:  # noqa: F811
    now = datetime.now(timezone.utc)
    activate(db, now, everything=True)
    db.commit()
    return now


def test_before_the_start_it_sweeps_as_it_did(db, workspace, lane):  # noqa: F811
    file, folder = make_file(lane / "old.txt"), make_folder(lane / "unit")
    now = datetime.now(timezone.utc)
    assert sweep(db, workspace, now + 6 * DAY).working_files_trimmed == 0 and file.exists()
    assert sweep(db, workspace, now + 60 * DAY).working_files_trimmed == 2
    assert not file.exists() and not folder.exists()


def test_it_takes_what_was_there_before_the_start_and_nothing_made_since(db, workspace, lane):  # noqa: F811
    file, folder = make_file(lane / "old.txt"), make_folder(lane / "unit")
    begun = start(db)
    since = [make_file(lane / "new.txt"), make_folder(lane / "new-unit")]
    copied, copied_folder = make_file(lane / "copied.txt"), make_folder(lane / "copied-unit")
    for path in (copied, copied_folder, *copied_folder.rglob("*")):
        os.utime(path, (OLD, OLD))  # Brought in with the date it had elsewhere.

    report = sweep(db, workspace, begun + 10 * DAY)

    assert report.working_files_trimmed == 2 and report.working_trim_errors == 0
    assert not file.exists() and not folder.exists()
    assert all(path.exists() for path in (*since, copied, copied_folder, copied_folder / "sub" / "result.txt"))


@pytest.mark.parametrize("after, swept", [
    (13 * DAY, True), (14 * DAY - SECOND, True), (14 * DAY, False), (15 * DAY, False), (400 * DAY, False),
])
def test_it_ends_14_days_after_the_start(db, workspace, lane, after, swept):  # noqa: F811
    file = make_file(lane / "old.txt")
    begun = start(db)
    report = sweep(db, workspace, begun + after)
    assert report.working_files_trimmed == int(swept) and file.exists() is not swept
    assert report.working_trim_errors == 0


def test_a_clock_set_back_before_the_start_takes_nothing(db, workspace, lane):  # noqa: F811
    file = make_file(lane / "old.txt")
    activate(db, datetime.now(timezone.utc) + 30 * DAY, everything=True)
    assert sweep(db, workspace, datetime.now(timezone.utc) + 10 * DAY).working_files_trimmed == 0 and file.exists()


@pytest.mark.parametrize("after", [10 * DAY, 100 * DAY])
def test_records_of_files_an_agent_deleted_are_closed_before_and_after_it_ends(
        db, workspace, lane, after):  # noqa: F811
    gone, there = make_file(lane / "gone.md"), make_file(lane / "there.md")
    closed, active = register(db, gone), register(db, there)
    begun = start(db)
    gone.unlink()
    there.touch()
    sweep(db, workspace, begun + after)
    assert state_of(db, closed) == "tombstone"
    assert state_of(db, active) == ("active" if there.exists() else "tombstone")


@pytest.fixture
def helpers(db, workspace, lane):  # noqa: F811
    """The ``working`` folder of a helper that has finished, beside the lane's own."""
    thread(db, "helper")
    db.execute("UPDATE threads SET spawned_by=? WHERE id='helper'", (AGENT,))
    assert archive_settled_worker(db, "helper")
    db.commit()
    return workspace / ".threads" / "helper" / "working"


@pytest.mark.parametrize("after", [8 * DAY, 60 * DAY])
def test_the_start_for_finished_helpers_ends_it_for_their_folders_alone(
        db, workspace, lane, helpers, after):  # noqa: F811
    own, theirs = make_file(lane / "old.txt"), make_file(helpers / "old.txt")
    begun = datetime.now(timezone.utc)
    activate(db, begun)
    since = make_file(lane / "new.txt")

    report = sweep(db, workspace, begun + after)

    assert report.working_files_trimmed == 2 and report.working_trim_errors == 0
    assert theirs.exists() and not own.exists() and not since.exists()


def test_it_goes_on_for_a_helper_started_again(db, workspace, lane, helpers):  # noqa: F811
    theirs = make_file(helpers / "old.txt")
    begun = datetime.now(timezone.utc)
    activate(db, begun)
    assert reactivate_retired_worker(db, "helper")
    db.commit()
    assert sweep(db, workspace, begun + 60 * DAY).working_files_trimmed == 1 and not theirs.exists()


def test_before_any_start_it_sweeps_a_finished_helpers_folder(db, workspace, lane, helpers):  # noqa: F811
    theirs = make_file(helpers / "old.txt")
    now = datetime.now(timezone.utc)
    assert sweep(db, workspace, now + 60 * DAY).working_files_trimmed == 1 and not theirs.exists()


def test_it_leaves_the_folder_of_a_helper_once_made_a_standing_agent(db, workspace, lane, helpers):  # noqa: F811
    db.execute("UPDATE threads SET agent_responsibility='Keeps the books', agent_status='inactive' WHERE id='helper'")
    db.commit()
    theirs = make_file(helpers / "old.txt")
    now = datetime.now(timezone.utc)
    assert sweep(db, workspace, now + 60 * DAY).working_files_trimmed == 0 and theirs.exists()


def test_a_later_start_for_everything_ends_it_14_days_after_that(db, workspace, lane, helpers):  # noqa: F811
    own, theirs = make_file(lane / "old.txt"), make_file(helpers / "old.txt")
    begun = datetime.now(timezone.utc)
    activate(db, begun - 20 * DAY)
    activate(db, begun, everything=True)
    assert sweep(db, workspace, begun + 15 * DAY).working_files_trimmed == 0
    assert sweep(db, workspace, begun + 10 * DAY).working_files_trimmed == 1
    assert theirs.exists() and not own.exists()


@pytest.mark.parametrize("after", [10 * DAY, 100 * DAY])
def test_records_of_files_a_finished_helper_deleted_are_still_closed(
        db, workspace, lane, helpers, after):  # noqa: F811
    gone = make_file(helpers / "gone.md")
    closed = register(db, gone, "helper")
    begun = datetime.now(timezone.utc)
    activate(db, begun)
    gone.unlink()
    sweep(db, workspace, begun + after)
    assert state_of(db, closed) == "tombstone"


@pytest.mark.parametrize("stored", ["{", "[]", '{"activated_at": 7}', '{"activated_at": "soon"}'])
def test_a_start_that_cannot_be_read_takes_nothing_and_is_counted(db, workspace, lane, stored):  # noqa: F811
    file = make_file(lane / "old.txt")
    db.execute("INSERT INTO settings(key,value,updated_at) VALUES (?,?,'t')", (STATE_KEY, stored))
    db.commit()
    report = sweep(db, workspace, datetime.now(timezone.utc) + 60 * DAY)
    assert (report.working_files_trimmed, report.working_trim_errors) == (0, 1) and file.exists()
