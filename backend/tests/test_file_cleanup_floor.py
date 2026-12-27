"""Every entry waits out the 14 days after the rollout, however new it looks.

Nothing on disk shows that an entry is new: a save can replace an old file with a new one,
and an old file can be moved into a folder made a minute ago. The files here are made,
copied and moved for real, around a rollout stamped at the real time between.

Approved file keep and cleanup design, project owner's decision 2026-12-01: FK1 and FK9.
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import subprocess
from time import sleep

import pytest

from core import file_cleanup as cleanup
from core.file_cleanup_state import activate
from infra.database import get_db
from registry.keep_facts import refresh_for_thread
from registry.keep_pane import pane_keep_fields
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, DAY, SECOND, STARTED, agent, make_file, make_folder, newest, register, workspace,
)

OLD = (STARTED - 100 * DAY).timestamp()


def _start(db) -> datetime:
    """Activate the cleanup now, with everything made so far before it and the rest after."""
    db.execute("DELETE FROM file_cleanup_rollout")
    db.commit()
    sleep(0.02)
    started = datetime.now(timezone.utc)
    activate(db, started)
    sleep(0.02)
    return started


def _save_by_replacing(path: Path) -> None:
    make_file(path.with_name("new"), "changed").replace(path)


def _leaves_at(db, entry: Path, when: datetime) -> None:
    """The entry is there a second before ``when`` and the cleanup takes it a second after."""
    assert cleanup.run_cleanup(db, now=when - SECOND).removed == [] and os.path.lexists(entry)
    assert cleanup.run_cleanup(db, now=when + SECOND).removed == [entry] and not os.path.lexists(entry)


def test_a_file_that_existed_waits_though_saving_it_again_made_a_new_one(isolated_db, workspace, agent):  # noqa: F811
    db = get_db()
    file = make_file(agent / "working" / "draft.md")
    started = _start(db)
    _save_by_replacing(file)

    _leaves_at(db, file, started + 14 * DAY)


def test_a_folder_that_existed_waits_though_a_file_in_it_is_new(isolated_db, workspace, agent):  # noqa: F811
    db = get_db()
    folder = make_folder(agent / "working" / "draft")
    started = _start(db)
    _save_by_replacing(folder / "top.txt")

    _leaves_at(db, folder, started + 14 * DAY)


@pytest.mark.parametrize("place", ["working", "scratch"])
def test_a_new_folder_waits_with_what_existed_and_was_moved_into_it(
        isolated_db, workspace, agent, place):  # noqa: F811
    db = get_db()
    notes = make_file(agent / place / "old-notes.md")
    unit = make_folder(agent / place / "old-unit")
    started = _start(db)
    archive = agent / place / "archive"
    archive.mkdir()
    notes.rename(archive / notes.name)
    unit.rename(archive / unit.name)

    _leaves_at(db, archive, started + 14 * DAY)


@pytest.mark.parametrize("kind", ["folder", "file", "link to a folder"])
def test_what_is_made_in_the_first_week_waits_too(isolated_db, workspace, agent, kind):  # noqa: F811
    db = get_db()
    started = _start(db)
    entry = agent / "working" / "new"
    if kind == "folder":
        make_folder(entry)
    elif kind == "file":
        make_file(entry)
    else:
        entry.symlink_to(make_folder(workspace / "elsewhere"), target_is_directory=True)

    _leaves_at(db, entry, started + 14 * DAY)


#: Each way an item with old dates can arrive.
ARRIVALS = {
    "cp -R": lambda source, target: subprocess.run(["cp", "-R", source, target], check=True),
    "cp -Rp": lambda source, target: subprocess.run(["cp", "-Rp", source, target], check=True),
    "copytree or copy2": lambda source, target: (
        shutil.copytree if source.is_dir() else shutil.copy2)(source, target),
    "a rename": lambda source, target: source.rename(target),
    "made again and dated back": lambda source, target: _date_back(
        make_folder(target) if source.is_dir() else make_file(target)),
}


def _date_back(path: Path) -> None:
    for item in (*path.rglob("*"), path):
        os.utime(item, (OLD, OLD))


@pytest.mark.parametrize("how", ARRIVALS)
@pytest.mark.parametrize("kind", ["folder", "file"])
def test_an_item_that_arrives_with_old_dates_never_leaves_early(isolated_db, workspace, agent, how, kind):  # noqa: F811
    """Arriving is itself a change, and the entry waits out the 14 days like any other."""
    db = get_db()
    source = (make_folder if kind == "folder" else make_file)(workspace / "elsewhere" / "source")
    _date_back(source)
    started = _start(db)
    target = agent / "working" / "arrived"
    ARRIVALS[how](source, target)

    assert newest(target) > started
    _leaves_at(db, target, started + 14 * DAY)


def test_a_change_after_the_first_week_counts_seven_days_from_it(isolated_db, workspace, agent):  # noqa: F811
    """The floor only ever delays: once 7 days from the last change is later, that is the date."""
    db = get_db()
    folder = make_folder(agent / "working" / "draft")
    changed = newest(folder)
    db.execute("DELETE FROM file_cleanup_rollout")
    db.commit()
    activate(db, changed - 10 * DAY)

    _leaves_at(db, folder, changed + 7 * DAY)


@pytest.mark.parametrize("made", ["before", "after"])
def test_the_files_list_shows_the_date_the_cleanup_uses(isolated_db, workspace, agent, made):  # noqa: F811
    db = get_db()
    folder = agent / "working" / "draft"
    if made == "before":
        make_folder(folder)
    _start(db)
    page = make_file(folder / "page.md")
    db.execute("INSERT INTO threads(id,user_id,model,created_at,updated_at) VALUES (?,'user-1','model','t','t')",
               (AGENT,))
    register(db, page)

    assert refresh_for_thread(AGENT)
    kept, leaves = pane_keep_fields(db, {str(page): page}, datetime.now(timezone.utc))[str(page)]

    assert kept is False
    _leaves_at(db, folder, datetime.fromisoformat(leaves))
