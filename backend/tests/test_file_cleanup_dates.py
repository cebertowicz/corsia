"""After a night, the Files list shows the day a finished helper's folders leave.

Each test here runs the real nightly run and reads the real Files-list answer.
Approved file keep and cleanup design, project owner's decision 2026-12-01 (FK5).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

import pytest

from core import file_cleanup as cleanup
from core.file_cleanup_state import activate
from core.thread_lifecycle import reactivate_retired_worker
from jobs import file_cleanup_run as run
from registry.keep_facts import cached_states
from registry.keep_pane import pane_keep_fields
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    DAY, SECOND, STARTED, db, make_file, make_folder, register, workspace,
)
from tests.test_file_cleanup_first_wait import HELPER, STARTER, settled
from tests.test_file_cleanup_night import state, thread
from tests.test_file_cleanup_start import fresh  # noqa: F401  (fixture)
from tests.test_file_cleanup_whole_life import _midday


@pytest.fixture
def helpers(fresh, workspace):  # noqa: F811
    """An install whose cleanup covers finished helpers' files alone, started 30 days back."""
    thread(fresh, STARTER)
    activate(fresh, STARTED - 30 * DAY)
    return fresh


def _night(db, at):
    run.run_once(db, at)
    assert state(db, at)[0] == "ok"


def _shown(db, path):
    """What the Files list gives for one row: whether kept, and its leave date or None."""
    return pane_keep_fields(db, {str(path): path}, datetime.now(timezone.utc))[str(path)]


def _events(db):
    return [json.loads(row[0]) for row in db.execute(
        "SELECT attributes FROM outcome_events WHERE event_name='document.file_cleanup.dates_filled' ORDER BY rowid")]


def test_a_finished_helpers_folder_shows_the_day_it_leaves(helpers, workspace):
    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "drafts")
    page = make_file(drafts / "page.md")
    register(db, page, HELPER)
    register(db, page, STARTER)  # The starter's list holds the helper's file too.
    _night(db, _midday())

    kept, leaves = _shown(db, page)
    assert kept is False and leaves is not None
    events = _events(db)
    assert [event["result"] for event in events] == ["ok"] and events[0]["stored"] >= 1

    # The day the list shows is the day the cleanup uses.
    leaves_at = datetime.fromisoformat(leaves)
    assert cleanup.run_cleanup(db, now=leaves_at - SECOND).removed == []
    assert [str(path) for path in cleanup.run_cleanup(db, now=leaves_at + SECOND).removed] == [str(drafts)]


def test_a_lasting_agents_folder_and_a_repository_show_no_date(helpers, workspace):
    db = helpers
    settled(db)
    thread(db, "at-work")
    lasting = make_folder(workspace / ".threads" / "at-work" / "working" / "draft")
    register(db, lasting / "top.txt", "at-work")
    clone = make_folder(workspace / ".threads" / HELPER / "scratch" / "clone")
    (clone / ".git").mkdir()
    register(db, clone / "top.txt", HELPER)
    _night(db, _midday())

    assert _shown(db, lasting / "top.txt") == (None, None)
    assert _shown(db, clone / "top.txt") == (None, None)
    stored = db.execute("SELECT count(*) FROM file_keep_entry_facts WHERE path IN (?,?)",
                        (str(lasting.resolve()), str(clone.resolve()))).fetchone()[0]
    assert stored == 0


def test_a_folder_kept_by_a_nested_marker_reads_kept_with_no_date(helpers, workspace):
    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "kept")
    (drafts / "sub" / ".corsia-keep").write_text("")
    register(db, drafts / "top.txt", HELPER)
    _night(db, _midday())

    assert _shown(db, drafts / "top.txt") == (True, None)


def test_a_helper_started_again_loses_its_stored_answer_the_next_night(helpers, workspace):
    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "drafts")
    top = drafts / "top.txt"
    register(db, top, HELPER)
    at = _midday()
    _night(db, at)
    assert cached_states(db, [top])[top] is not None

    assert reactivate_retired_worker(db, HELPER)
    db.commit()
    _night(db, at + DAY)
    assert cached_states(db, [top]).get(top) is None
    assert _shown(db, top) == (None, None)


def test_a_registration_during_the_walk_does_not_lose_the_fill(helpers, workspace, monkeypatch):
    from core import file_cleanup_dates as dates

    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "drafts")
    top = drafts / "top.txt"
    register(db, top, HELPER)
    real = dates.entry_facts
    walked_once = []

    def walking(entry):
        facts = real(entry)
        if not walked_once:
            walked_once.append(True)
            register(db, make_file(workspace / ".threads" / STARTER / "working" / "late.md"), STARTER)
        return facts

    monkeypatch.setattr(dates, "entry_facts", walking)
    fill = dates.refresh(db, dates.covered_registrations(db))
    assert fill.result == "ok"
    assert cached_states(db, [top])[top] is not None


def test_a_fill_that_raises_leaves_the_night_ok_and_unretried(helpers, workspace, monkeypatch):
    db = helpers
    settled(db)
    drafts = make_folder(workspace / ".threads" / HELPER / "scratch" / "drafts")
    register(db, drafts / "top.txt", HELPER)

    def raiser(*args, **kwargs):
        raise OSError("fill failed")

    monkeypatch.setattr(run, "refresh", raiser)
    at = _midday()
    _night(db, at)

    status, result = state(db, at)
    assert status == "ok" and result["notes_written"] is True
    assert [event["result"] for event in _events(db)] == ["failed"]
    assert not run.needs_worker(db, at + timedelta(hours=1))