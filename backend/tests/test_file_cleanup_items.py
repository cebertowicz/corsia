"""What is one item in an agent's folder, and what of it is the platform's own.

Approved file keep and cleanup design, project owner's decision 2026-12-01.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core import file_cleanup as cleanup
from core.thread_lifecycle import run_retention_sweep
from registry.keep_areas import WorkAreas
from registry.keep_pane import pane_keep_fields
from registry.keep_store import write_keep
from registry.shared_principals import UI_PRINCIPAL
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, SOON, STARTED, agent, db, make_file, make_folder, register, removals, workspace,
)
from tests.test_cleanup_readers_agree import _code_copy
from tests.test_deleters_honor_keep import _worker
from tests.test_keep_file_tool import _thread


def _keep(db, path) -> None:  # noqa: F811
    write_keep(path, kind="agent", by_id=AGENT, source="manual", db=db, at=STARTED.isoformat())


def test_each_thing_in_scratch_leaves_on_its_own(db, agent):  # noqa: F811
    scratch = agent / "scratch"
    kept, loose, folder = make_folder(scratch / "kept"), make_file(scratch / "a.md"), make_folder(scratch / "b")
    _keep(db, kept / "top.txt")

    report = cleanup.run_cleanup(db, now=SOON)

    assert sorted(report.removed) == [loose, folder] and sorted(removals(db)) == [str(loose), str(folder)]
    assert sorted(scratch.iterdir()) == [kept]


def test_a_scratch_folder_that_is_a_link_is_never_listed(db, workspace, agent):  # noqa: F811
    elsewhere = make_folder(workspace / "elsewhere")
    (agent / "scratch").symlink_to(elsewhere, target_is_directory=True)

    report = cleanup.run_cleanup(db, now=SOON)

    assert report.removed == [] and (elsewhere / "top.txt").exists() and (agent / "scratch").is_symlink()


def test_the_scratch_folder_is_no_entry_and_no_working_folder(db, workspace, agent):  # noqa: F811
    file = make_file(agent / "scratch" / "trip" / "notes.md")
    areas = WorkAreas(db, workspace=workspace)

    assert areas.entry_for(agent / "scratch") is None
    assert areas.entry_for(file) == (agent / "scratch", agent / "scratch" / "trip")
    assert areas.is_working_root(agent / "working") and not areas.is_working_root(agent / "scratch")


@pytest.mark.parametrize("name", ["shared", "workers"])
def test_the_nightly_cleanup_never_takes_the_platforms_shared_and_workers(db, agent, name):  # noqa: F811
    folder, control = make_folder(agent / name), make_folder(agent / "notes")

    report = cleanup.run_cleanup(db, now=SOON)

    assert report.removed == [control] and (folder / "sub" / "result.txt").exists()


@pytest.mark.parametrize("name", ["shared", "workers"])
def test_the_files_list_shows_no_leave_date_for_what_the_nightly_cleanup_never_takes(db, agent, name):  # noqa: F811
    files = [make_file(agent / place / "report.md") for place in (name, "notes")]
    for file in files:
        _keep(db, file)
    db.commit()
    near = STARTED + (SOON - STARTED) * 4  # Ten days before the Keeps end, when a date is shown.

    fields = pane_keep_fields(db, {str(file): file for file in files}, near)

    assert fields[str(files[0])] == (True, None)
    assert fields[str(files[1])][0] is True and fields[str(files[1])][1] is not None


@pytest.mark.parametrize("name", ["shared", "workers"])
@pytest.mark.parametrize("kept", [True, False])
def test_the_purge_still_honors_a_keep_in_shared_and_workers(db, workspace, name, kept):  # noqa: F811
    purged = workspace / ".threads" / _worker(db, _thread(db, "owner"), SOON)
    file, loose = make_file(purged / name / "report.md"), make_file(purged / "loose.md")
    if kept:
        _keep(db, file)
    db.commit()

    run_retention_sweep(db, now=SOON, workspace=workspace)

    assert file.exists() is kept and not loose.exists()


def test_the_purge_takes_only_what_nothing_holds_in_scratch(db, workspace):  # noqa: F811
    purged = workspace / ".threads" / _worker(db, _thread(db, "owner"), SOON)
    scratch = purged / "scratch"
    kept, unkept = make_file(scratch / "kept" / "report.md"), make_file(scratch / "unkept" / "report.md")
    mine, copy = make_file(scratch / "mine" / "letter.md"), make_file(scratch / "code" / "copy" / "main.py")
    _keep(db, kept)
    register(db, mine, UI_PRINCIPAL)
    _code_copy(db, workspace, copy.parent)

    report = run_retention_sweep(db, now=SOON, workspace=workspace)

    assert kept.exists() and mine.exists() and copy.exists() and not unkept.parent.exists()
    assert report.purge_cleanup_errors == 0


def test_the_purge_drops_an_emptied_scratch_folder(db, workspace):  # noqa: F811
    purged = workspace / ".threads" / _worker(db, _thread(db, "owner"), SOON)
    make_file(purged / "scratch" / "unkept.md")
    kept = make_file(purged / "notes" / "report.md")
    _keep(db, kept)
    db.commit()

    run_retention_sweep(db, now=SOON, workspace=workspace)

    assert kept.exists() and sorted(purged.iterdir()) == [kept.parent]


@pytest.mark.parametrize("in_work_area", [1, 0])
def test_a_cached_answer_for_the_whole_scratch_folder_is_not_used(db, agent, in_work_area):  # noqa: F811
    """A build that took ``scratch`` for one entry may have stored its answer; ``in_work_area`` 0 is a person's."""
    file = make_file(agent / "scratch" / "draft.md")
    entry = agent / "scratch" if in_work_area else file
    db.execute("INSERT INTO file_keep_entry_facts(path,root,in_work_area,kept,kept_at,source,newest,computed_at) "
               "VALUES (?,?,?,?,?,?,?,?)",
               (str(entry), str(agent) if in_work_area else None, in_work_area, in_work_area,
                STARTED.isoformat() if in_work_area else None, "manual" if in_work_area else None,
                STARTED.timestamp() if in_work_area else None, STARTED.isoformat()))
    db.execute("INSERT INTO file_keep_paths(path,entry_path) VALUES (?,?)", (str(file), str(entry)))
    db.commit()

    fields = pane_keep_fields(db, {str(file): file}, datetime.now(timezone.utc))

    assert fields[str(file)][0] is False and fields[str(file)][1] is not None
