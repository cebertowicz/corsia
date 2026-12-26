"""An entry moved aside that is still wanted, and one that has left but for its bytes, are never confused.

Both sit in a holding folder. Only the second has its Deleted record, and only the second
may be deleted. When nobody can tell which it is, it is still wanted.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest

from core import file_cleanup_remove as remover
from core.file_cleanup_state import load_state
from jobs import file_cleanup_run as run
from prompts.file_cleanup_text import quoted
from registry.holding import holding_name
from registry.keep_removals import record_removal
from registry.keep_store import write_keep
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, DAY, SECOND, SOON, STARTED, agent, db, holding_folders, make_file, make_folder, workspace,
)
from tests.test_file_cleanup_health import records
from tests.test_file_cleanup_names import HELD, projects  # noqa: F401  (fixture)
from tests.test_file_cleanup_night import local, state
from tests.test_file_cleanup_notes import notes, owner  # noqa: F401  (fixture)

NOW = local(SOON)


ASIDE = "aside and could not put it back, for example because something new has the same name. "
STILL_NEEDED = "Treat it as still needed: don't delete it. "


def still_wanted(db, area: Path, name: str = "wanted.md") -> Path:  # noqa: F811
    """A held entry with no record, whose place something new has taken. The new one is kept."""
    held = make_file(area / holding_name(STARTED) / name, "old")
    write_keep(make_file(area / name, "new"), kind="agent", by_id=AGENT, source="manual", db=db, at=SOON.isoformat())
    db.commit()
    return held


def undeleted(db, area: Path, name: str = "left") -> tuple[Path, Path]:  # noqa: F811
    """A held entry with its record, whose bytes the disk refuses to delete: its old path, and where it is."""
    at = STARTED + SECOND
    held = make_folder(area / holding_name(at) / name)
    record_removal(area / name, owner_thread_id=AGENT, is_folder=True, db=db, now=at)
    (held / "sub").chmod(0o555)
    return area / name, held


@pytest.fixture
def unreadable_record(monkeypatch):
    """Switch on and off a database that can't say whether an entry's record exists."""
    real, broken = remover.is_recorded, {"now": False}

    def ask(*args):
        if broken["now"]:
            raise sqlite3.OperationalError("disk I/O error")
        return real(*args)

    monkeypatch.setattr(remover, "is_recorded", ask)
    return lambda on: broken.update(now=on)


def test_the_two_kinds_stay_apart_in_the_night_its_names_and_its_health_record(
        db, agent, owner):  # noqa: F811
    wanted = still_wanted(db, agent / "working")
    left, held = undeleted(db, agent / "working")
    try:
        run.run_once(db, NOW)

        status, result = state(db, NOW)
        assert status == "ok" and result["stuck"] == sorted([str(left), str(wanted)])
        assert result["still_wanted"] == [str(wanted)]
        problems = load_state(db)["problems"]
        assert (set(problems["wanted"]), set(problems["stuck"])) == ({str(wanted)}, {str(left)})
        note = notes(db)[-1]
        assert (f"It moved 1 entry {ASIDE}{STILL_NEEDED}It is at {quoted(str(wanted))}, "
                "and can be moved back under another name.") in note
        assert f"It could not remove 1 entry: {quoted(str(left))}." in note
        record = records(db)[-1]
        assert (record["held"], record["undeleted"], record["stuck"]) == (1, 1, 2)
        assert wanted.read_text() == "old" and held.exists()

        run.run_once(db, NOW + DAY)
        note = notes(db)[-1]
        assert ("1 entry it moved aside on earlier nights, already named, is still there and still needed: "
                "don't delete it.") in note
        assert "1 entry it could not remove on earlier nights, already named, was still there." in note
        assert str(wanted) not in note and str(left) not in note
    finally:
        (held / "sub").chmod(0o755)


def test_in_a_local_models_only_project_both_kinds_are_counted_and_not_named(
        db, projects, owner):  # noqa: F811
    area = projects / "secret" / "working"
    wanted = still_wanted(db, area, "payroll.txt")
    _left, held = undeleted(db, area, "merger")
    try:
        run.run_once(db, NOW)
    finally:
        (held / "sub").chmod(0o755)

    note = notes(db)[-1]
    assert f"It moved 1 entry {ASIDE}{STILL_NEEDED}It is {HELD.format(1)}." in note
    assert f"It could not remove 1 entry, {HELD.format(1)}." in note
    assert not any(word in note for word in ("payroll", "merger", ".corsia-removing", str(area)))
    assert state(db, NOW)[1]["still_wanted"] == [str(wanted)]


def test_an_entry_can_change_kind_between_nights(db, agent, owner, unreadable_record):  # noqa: F811
    left, held = undeleted(db, agent / "working")
    seen = []
    try:
        for night, unread in enumerate((True, False, True)):
            unreadable_record(unread)
            run.run_once(db, NOW + night * DAY)
            result = state(db, NOW + night * DAY)[1]
            seen.append((result["stuck"], result["still_wanted"]))
            assert (records(db)[-1]["held"], records(db)[-1]["undeleted"]) == ((1, 0) if unread else (0, 1))
            assert held.exists()
            problems = load_state(db)["problems"]
            assert set(problems["wanted"]) == set(result["still_wanted"])
            assert set(problems["stuck"]) == set(result["stuck"]) - set(result["still_wanted"])
            # Named again each time, as what it is now.
            note = notes(db)[-1]
            assert (f"{STILL_NEEDED}It is at {quoted(str(held))}" in note) is unread
            assert (f"It could not remove 1 entry: {quoted(str(left))}." in note) is not unread
    finally:
        (held / "sub").chmod(0o755)
    assert seen == [([str(held)], [str(held)]), ([str(left)], []), ([str(held)], [str(held)])]
    unreadable_record(False)
    run.run_once(db, NOW + 3 * DAY)
    assert state(db, NOW + 3 * DAY)[1]["stuck"] == [] and holding_folders(agent) == []


@pytest.mark.parametrize("second", ["sees it recorded", "never gets there"])
def test_a_second_attempt_corrects_the_kind_only_when_it_saw_the_entry(
        db, agent, owner, unreadable_record, monkeypatch, second):  # noqa: F811
    left, held = undeleted(db, agent / "working")
    real = run.run_cleanup

    def cut_short(*args, **kwargs):
        if state(db, NOW)[1]["attempt"] == 1 or second == "sees it recorded":
            real(*args, **kwargs)
        raise OSError("the disk went away")

    monkeypatch.setattr(run, "run_cleanup", cut_short)
    try:
        for unread in (True, False):
            unreadable_record(unread)
            run.run_once(db, NOW)
    finally:
        (held / "sub").chmod(0o755)

    status, result = state(db, NOW)
    assert status == "ended"
    expected = ([str(left)], []) if second == "sees it recorded" else ([str(held)], [str(held)])
    assert (result["stuck"], result["still_wanted"]) == expected
