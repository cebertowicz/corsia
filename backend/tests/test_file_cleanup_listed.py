"""Nothing leaves an agent's folder before a warning that had two nights to be read.

Every night here is one run of the real nightly job, and only what an earlier night really
listed may leave. ``test_file_cleanup_whole_life`` shows that nothing changes on a computer
that runs every night.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path

import pytest

from core import file_cleanup_remove as remover
from core.file_cleanup_listed import first_listings
from infra.corsia_agent import set_corsia_agent
from jobs import file_cleanup_run as run
from prompts.file_cleanup_text import quoted
from registry.keep_store import write_keep
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, DAY, agent, db, holding_folders, just_before, make_file, make_folder, newest, real_listings, register,
    removals, workspace,
)
from tests.file_cleanup_process import STOPPED
from tests.test_file_cleanup_names import break_notes
from tests.test_file_cleanup_night import child, joined, state, thread
from tests.test_file_cleanup_notes import OWNER, SUCCESSOR, consume, notes, owner  # noqa: F401  (fixture)
from tests.test_file_cleanup_start import fresh  # noqa: F401  (fixture)

LEAVING = "file_cleanup.leaving"
pytestmark = pytest.mark.usefixtures("real_listings")


@pytest.fixture
def started() -> datetime:
    """Now, in a zone where it is about noon, so every night of a test is due and none crosses midnight."""
    now = datetime.now(timezone.utc)
    return now.astimezone(timezone(timedelta(hours=12 - now.hour)))


def night(db, started: datetime, number: int) -> list[str]:  # noqa: F811
    """Run the night ``number`` days after the start; what it removed."""
    before = len(removals(db))
    now = started + number * DAY + timedelta(hours=1)
    run.run_once(db, now)
    assert state(db, now)[0] == "ok"
    return removals(db)[before:]


def on_or_after(path: Path, started: datetime, number: int) -> str:
    return f"{quoted(str(path))} on or after {(started + number * DAY).date().isoformat()}"


def test_a_computer_off_across_the_last_two_days_warns_before_it_removes(
        fresh, workspace, agent, started):  # noqa: F811
    thread(fresh)
    entries = [make_folder(agent / "working" / "draft"), make_file(agent / "scratch" / "notes.md"),
               make_file(agent / "loose.txt")]
    shared = make_file(workspace / "working" / "shared.txt")
    run.run_once(fresh, started, everything=True)
    for number in range(1, 6):
        assert night(fresh, started, number) == []
    assert notes(fresh, AGENT, LEAVING) == []

    # Nobody is warned about a shared working folder, so what is in it doesn't wait.
    assert night(fresh, started, 30) == [str(shared)]
    assert all(entry.exists() for entry in entries)
    [note] = notes(fresh, AGENT, LEAVING)
    # Their own date was day 14. The warning gives the first night that can take them.
    assert all(on_or_after(entry, started, 32) in note for entry in entries)

    assert night(fresh, started, 31) == []
    assert all(on_or_after(entry, started, 32) in notes(fresh, AGENT, LEAVING)[-1] for entry in entries)
    assert set(night(fresh, started, 32)) == {str(entry) for entry in entries}
    assert len(notes(fresh, AGENT, LEAVING)) == 2


@pytest.mark.parametrize(("nights", "leaves"), [
    ((5, 6, 7), 7),  # every night
    ((5, 7), 7),  # the second listing missed: the first still gave two nights
    ((6, 7, 8), 8),  # the first listing missed
    ((5, 9), 9),  # off when it was due, but warned before that
    ((8, 9, 10), 10),  # both missed
])
def test_a_missed_night_delays_only_what_it_left_unwarned(db, agent, started, nights, leaves):  # noqa: F811
    thread(db)
    entry = make_file(agent / "working" / "draft.md")
    left = [number for number in nights if night(db, started, number)]
    assert left == [leaves] and not entry.exists()
    assert len(notes(db, AGENT, LEAVING)) == len(nights) - 1 and quoted(str(entry)) in notes(db, AGENT, LEAVING)[0]


def test_a_night_whose_notes_failed_twice_warned_nobody(db, agent, started, monkeypatch):  # noqa: F811
    thread(db)
    entry = make_file(agent / "working" / "draft.md")
    fifth = started + 5 * DAY + timedelta(hours=1)
    with monkeypatch.context() as patch:
        break_notes(patch, times=2)
        run.run_once(db, fifth)
        run.run_once(db, fifth)
    status, result = state(db, fifth)
    assert status == "ended" and str(entry) in result["leaving"][AGENT] and notes(db, AGENT, LEAVING) == []

    assert night(db, started, 6) == [] and night(db, started, 7) == []
    assert on_or_after(entry, started, 8) in notes(db, AGENT, LEAVING)[-1]
    assert night(db, started, 8) == [str(entry)]


def test_a_night_stopped_twice_carries_on_the_next_with_its_notes_still_true(
        db, workspace, agent, owner, started):  # noqa: F811
    thread(db)
    entries = [make_folder(agent / "working" / name) for name in ("first", "second", "third")]
    assert night(db, started, 5) == [] and night(db, started, 6) == []
    warned = notes(db, AGENT, LEAVING)
    assert all(on_or_after(entry, started, 7) in warned[-1] for entry in entries)

    seventh = started + 7 * DAY + timedelta(hours=1)
    for point in ("recorded", "moved"):  # One stops with an entry already gone, the other with one only moved aside.
        joined(child(db, workspace, "night", now=seventh.isoformat(), stop=point), STOPPED)
    [gone] = removals(db)
    [moved] = [entry for entry in entries if not entry.exists() and str(entry) != gone]
    [untouched] = [entry for entry in entries if entry.exists()]
    run.run_once(db, seventh)  # The day's two attempts are used: this only settles what was held.
    assert state(db, seventh)[0] == "ended" and removals(db) == [gone] and not holding_folders(workspace)
    assert not Path(gone).exists() and any(moved.iterdir()) and any(untouched.iterdir())
    assert "It failed and its one retry did not finish. It runs again the next night." in notes(db)[-1]

    # The one put back was moved, which counts as a change: it is warned of again before it can leave.
    assert night(db, started, 8) == [str(untouched)] and any(moved.iterdir())
    [again] = notes(db, AGENT, LEAVING)[len(warned):]
    assert on_or_after(moved, started, 10) in again and quoted(str(untouched)) not in again
    assert night(db, started, 9) == [] and night(db, started, 10) == [str(moved)]
    assert not holding_folders(workspace) and not any(entry.exists() for entry in entries)


def test_an_item_changed_after_it_was_listed_is_listed_again_for_its_new_date(
        db, agent, started):  # noqa: F811
    thread(db)
    entry = make_file(agent / "working" / "draft.md")
    assert night(db, started, 5) == []
    changed = (started + 2 * DAY).timestamp()
    os.utime(entry, (changed, changed))  # So it now leaves on day 9.
    assert night(db, started, 10) == [] and entry.exists()
    assert night(db, started, 11) == [] and night(db, started, 12) == [str(entry)]


def test_a_keep_that_ended_does_not_revive_an_older_listing(db, agent, started):  # noqa: F811
    thread(db)
    entry = make_file(agent / "working" / "draft.md")
    assert night(db, started, 5) == []
    write_keep(entry, kind="agent", by_id=AGENT, source="manual", db=db, at=(started + 6 * DAY).isoformat())
    db.commit()
    assert night(db, started, 96) == [] and night(db, started, 98) == [str(entry)]


@pytest.mark.parametrize("moment", ["_check", "_record"])
def test_the_last_checks_hold_an_entry_whose_date_is_no_longer_the_one_warned_of(
        db, agent, started, monkeypatch, moment):  # noqa: F811
    """The new date has passed too, so only the warning keeps it here."""
    thread(db)
    entry = make_file(agent / "scratch" / "draft.md")
    record = register(db, entry, retention="durable")  # Which holds it for 90 days.
    assert night(db, started, 88) == [] and night(db, started, 89) == []

    def end_the_registration() -> None:
        db.execute("UPDATE artifact_registrations SET retired_at='t' WHERE artifact_id=?", (record,))
        db.commit()

    done = just_before(monkeypatch, remover, moment, end_the_registration)
    assert night(db, started, 90) == [] and done and entry.read_text() == "work"
    assert night(db, started, 91) == []
    assert on_or_after(entry, started, 93) in notes(db, AGENT, LEAVING)[-1]
    assert night(db, started, 92) == [] and night(db, started, 93) == [str(entry)]


@pytest.fixture
def finished(db, workspace, owner) -> Path:  # noqa: F811
    """A file of an agent that has finished, and one of the CORSIA agent, which is warned about both."""
    thread(db)
    thread(db, SUCCESSOR)
    db.execute("UPDATE threads SET lifecycle_state='archived' WHERE id=?", (AGENT,))
    db.commit()
    make_file(workspace / ".threads" / OWNER / "working" / "mine.md")
    return make_file(workspace / ".threads" / AGENT / "working" / "draft.md")


def test_a_warning_withdrawn_unread_is_given_again_to_whoever_is_warned_now(
        db, workspace, started, finished):  # noqa: F811
    mine = workspace / ".threads" / OWNER / "working" / "mine.md"
    assert night(db, started, 5) == [] and night(db, started, 6) == []
    [first, _second] = notes(db, OWNER, LEAVING)
    assert quoted(str(finished)) in first and quoted(str(mine)) in first

    set_corsia_agent(SUCCESSOR, db=db)
    assert notes(db, OWNER, LEAVING) == []

    assert night(db, started, 7) == [] and finished.exists() and mine.exists()
    [to_new], [to_old] = notes(db, SUCCESSOR, LEAVING), notes(db, OWNER, LEAVING)
    assert on_or_after(finished, started, 9) in to_new and quoted(str(mine)) not in to_new
    assert on_or_after(mine, started, 9) in to_old and quoted(str(finished)) not in to_old
    assert night(db, started, 8) == []
    assert set(night(db, started, 9)) == {str(finished), str(mine)}


def test_a_warning_already_read_keeps_its_listing(db, started, finished):  # noqa: F811
    assert night(db, started, 5) == []
    assert quoted(str(finished)) in consume(db)
    assert night(db, started, 6) == []
    set_corsia_agent(SUCCESSOR, db=db)  # Withdraws the second warning. The first was read two nights before.
    assert str(finished) in night(db, started, 7)


def test_the_first_listing_is_found_however_long_ago(db, agent, started):  # noqa: F811
    thread(db)
    entry = make_file(agent / "working" / "draft.md")
    assert night(db, started, 5) == [] and night(db, started, 6) == []
    leaves, today = newest(entry) + 7 * DAY, (started + 60 * DAY).date()
    assert first_listings(db, {entry: leaves}, today) == {entry: (started + 5 * DAY).date()}
    assert first_listings(db, {entry: leaves + timedelta(microseconds=1)}, today) == {}
    assert first_listings(db, {entry: leaves}, (started + 5 * DAY).date()) == {}  # Not the night asking.
