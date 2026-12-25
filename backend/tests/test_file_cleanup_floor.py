"""Which entries wait out the 14 days after the rollout.

Everything that existed at the rollout does. Only a folder made after it doesn't, by the
folder's own creation time; without one, as on Linux, it waits too. The files here are
made, copied and moved for real, around a rollout stamped at the real time between.

Approved file keep and cleanup design, project owner's decision 2026-12-01: FK1 and FK9.
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import stat
import subprocess
from time import sleep
from types import SimpleNamespace

import pytest

from core import file_cleanup as cleanup
from core.file_cleanup_state import activate
from infra.database import get_db
from registry.keep_facts import refresh_for_thread
from registry.keep_pane import pane_keep_fields
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, DAY, SECOND, STARTED, agent, make_file, make_folder, newest, register, workspace,
)

has_creation_time = pytest.mark.skipif(
    not hasattr(os.stat(__file__), "st_birthtime"), reason="this system gives no creation time")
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


@has_creation_time
@pytest.mark.parametrize("place", ["working", "scratch"])
def test_a_folder_made_after_the_rollout_leaves_seven_days_after_its_last_change(
        isolated_db, workspace, agent, place):  # noqa: F811
    db = get_db()
    _start(db)
    folder = make_folder(agent / place / "draft")

    _leaves_at(db, folder, newest(folder) + 7 * DAY)


@pytest.mark.parametrize("kind", ["file", "link to a folder"])
def test_a_file_or_a_link_made_after_the_rollout_waits(isolated_db, workspace, agent, kind):  # noqa: F811
    db = get_db()
    started = _start(db)
    entry = agent / "working" / "new"
    if kind == "file":
        make_file(entry)
    else:
        entry.symlink_to(make_folder(workspace / "elsewhere"), target_is_directory=True)

    _leaves_at(db, entry, started + 14 * DAY)


#: Each way an item with old dates can arrive, and whether the folder that arrives counts as made then.
ARRIVALS = {
    "cp -R": (lambda source, target: subprocess.run(["cp", "-R", source, target], check=True), True),
    "cp -Rp": (lambda source, target: subprocess.run(["cp", "-Rp", source, target], check=True), False),
    "copytree or copy2": (
        lambda source, target: (shutil.copytree if source.is_dir() else shutil.copy2)(source, target), False),
    "a rename": (lambda source, target: source.rename(target), False),
    "made again and dated back": (
        lambda source, target: _date_back(make_folder(target) if source.is_dir() else make_file(target)), False),
}


def _date_back(path: Path) -> None:
    for item in (*path.rglob("*"), path):
        os.utime(item, (OLD, OLD))


@pytest.mark.parametrize("how", ARRIVALS)
@pytest.mark.parametrize("kind", ["folder", "file"])
def test_an_item_that_arrives_with_old_dates_never_leaves_early(isolated_db, workspace, agent, how, kind):  # noqa: F811
    """Arriving is itself a change, so 7 days count from it; and what looks old waits out the 14."""
    db = get_db()
    source = (make_folder if kind == "folder" else make_file)(workspace / "elsewhere" / "source")
    _date_back(source)
    started = _start(db)
    arrive, new = ARRIVALS[how]
    target = agent / "working" / "arrived"
    arrive(source, target)

    arrived = newest(target)
    created = getattr(target.lstat(), "st_birthtime", None)
    assert arrived > started
    if kind == "folder" and created is not None:
        assert (created > started.timestamp()) is new
    counts_as_new = kind == "folder" and created is not None and new
    _leaves_at(db, target, arrived + 7 * DAY if counts_as_new else started + 14 * DAY)


def test_only_a_real_folder_with_a_creation_time_has_one():
    from registry.keep_walk import folder_created

    folder, file = SimpleNamespace(st_mode=stat.S_IFDIR), SimpleNamespace(st_mode=stat.S_IFREG, st_birthtime=5.0)
    assert folder_created(folder) is None and folder_created(file) is None
    folder.st_birthtime = 5.0
    assert folder_created(folder) == 5.0


def test_a_folder_without_a_creation_time_waits(isolated_db, workspace, agent, monkeypatch):  # noqa: F811
    from registry import keep_walk

    db = get_db()
    started = _start(db)
    folder = make_folder(agent / "working" / "draft")
    monkeypatch.setattr(keep_walk, "folder_created", lambda _info: None, raising=False)

    _leaves_at(db, folder, started + 14 * DAY)


@pytest.mark.parametrize("made", ["before", "after"])
def test_the_files_list_shows_the_date_the_cleanup_uses(isolated_db, workspace, agent, made):  # noqa: F811
    """The list reads the cached walk, which stores no creation time."""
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
