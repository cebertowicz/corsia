"""The folder of a script registered to run is held, for as long as the script may still run.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

import sqlite3

import pytest

from automation import schedules
from core import file_cleanup as cleanup, file_cleanup_remove as remover
from core.thread_lifecycle import run_retention_sweep
from registry.keep_store import write_keep
from tests.cleanup_script_helpers import pause_script, register_script
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, DAY, SECOND, SOON, STARTED, WHEN, agent, at, db, just_before, make_file, make_folder, removals, workspace,
)
from tests.registry_helpers import make_thread


@pytest.fixture
def owner(db) -> str:  # noqa: F811
    return make_thread(db)


@pytest.mark.parametrize("cadence", [3600, None])
def test_an_active_script_holds_its_folder_however_it_is_started(db, agent, owner, cadence):  # noqa: F811
    held, other = make_folder(agent / "working" / "tool"), make_folder(agent / "working" / "other")
    register_script(db, owner, make_file(held / "bin" / "run.py"), cadence=cadence)

    report = cleanup.run_cleanup(db, now=WHEN)

    assert report.removed == [other] and (held / "top.txt").exists()


def test_a_script_directly_in_the_agents_folder_holds_everything_in_it(db, workspace, agent, owner):  # noqa: F811
    held = [make_file(agent / "notes.md"), make_folder(agent / "working" / "a"), make_folder(agent / "scratch" / "b")]
    neighbour = make_folder(workspace / ".threads" / f"{AGENT}-2" / "working" / "c")
    register_script(db, owner, make_file(agent / "run.py"))

    report = cleanup.run_cleanup(db, now=WHEN)

    assert report.removed == [neighbour] and all(path.exists() for path in held)


def test_a_keep_on_the_agents_folder_reaches_no_further_than_before(db, agent):  # noqa: F811
    held, inside = make_file(agent / "notes.md"), make_folder(agent / "working" / "a")
    write_keep(agent, kind="agent", by_id=AGENT, source="manual", db=db, at=STARTED.isoformat())
    db.commit()

    report = cleanup.run_cleanup(db, now=SOON)

    assert report.removed == [inside] and held.exists()


def test_a_script_reached_through_a_link_holds_the_folder_it_leads_to(db, workspace, agent, owner):  # noqa: F811
    held = make_folder(agent / "working" / "tool")
    script = make_file(held / "run.py")
    (workspace / "tools").symlink_to(held, target_is_directory=True)
    register_script(db, owner, workspace / "tools" / script.name)

    assert cleanup.run_cleanup(db, now=WHEN).removed == [] and script.exists()


@pytest.mark.parametrize("offset, leaves", [(-SECOND, False), (SECOND, True)])
def test_a_paused_script_holds_for_ninety_days_from_its_pause(db, agent, owner, offset, leaves):  # noqa: F811
    held = make_folder(agent / "working" / "tool")
    paused = STARTED + 10 * DAY
    pause_script(db, register_script(db, owner, make_file(held / "run.py")), paused)

    report = cleanup.run_cleanup(db, now=paused + 90 * DAY + offset)

    assert report.removed == ([held] if leaves else []) and held.exists() is not leaves


def test_a_cancelled_script_holds_nothing(db, agent, owner):  # noqa: F811
    held = make_folder(agent / "working" / "tool")
    schedule = register_script(db, owner, make_file(held / "run.py"))
    assert schedules.cancel(schedule, thread_id=owner, actor_id=owner, db=db)

    assert cleanup.run_cleanup(db, now=SOON).removed == [held]


@pytest.mark.parametrize("moment", ["before the second walk", "after the move", "as the lock is taken"])
def test_a_script_paused_during_the_run_counts_from_its_pause(db, workspace, owner, at, moment):  # noqa: F811
    """The last check judges a paused script by its date, so an old pause does not hold and a new one does.

    In a shared folder, because an agent is warned again before an item of its own leaves on a new date.
    """
    entry = make_folder(workspace / "working" / "tool")
    script = make_file(entry / "run.py")
    ran = at(moment, lambda: pause_script(db, register_script(db, owner, script), WHEN - 91 * DAY))

    report = cleanup.run_cleanup(db, now=WHEN)

    if moment == "as the lock is taken":  # Its rows changed under the check; the next night judges them.
        assert ran and report.put_back == [entry] and entry.exists()
    else:
        assert ran and report.removed == [entry]


def test_schedules_that_cannot_be_read_remove_nothing(db, workspace, agent, monkeypatch):  # noqa: F811
    from registry import keep_state

    entries = [make_folder(agent / "working" / "a"), make_folder(agent / "scratch" / "b")]

    def unreadable(_db):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(keep_state, "registered_scripts", unreadable, raising=False)

    with pytest.raises(sqlite3.OperationalError):
        cleanup.run_cleanup(db, now=WHEN)
    run_retention_sweep(db, now=WHEN, workspace=workspace)

    assert all(entry.exists() for entry in entries) and removals(db) == []


def test_schedules_that_stop_being_readable_before_a_removal_keep_the_entry(db, agent, monkeypatch):  # noqa: F811
    from registry import keep_state

    entry = make_folder(agent / "working" / "a")

    def unreadable(_db):
        raise sqlite3.OperationalError("disk I/O error")

    ran = just_before(monkeypatch, remover, "_check",
                      lambda: monkeypatch.setattr(keep_state, "registered_scripts", unreadable, raising=False))

    report = cleanup.run_cleanup(db, now=WHEN)

    assert ran and report.unread == [entry] and entry.exists() and removals(db) == []
