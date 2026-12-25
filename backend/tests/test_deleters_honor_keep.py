"""The 7-day working sweep and the cleanup of a purged thread's folder honor Keep (#4254).

Every test here but the last drives the real
``core.thread_lifecycle.run_retention_sweep`` with its own ``now`` and
``workspace``; none calls a Keep reader in place of a deleter.
The fixtures and the ``_thread`` / ``_file`` / ``_keep`` helpers are the merged Keep
tool test's own (``tests/test_keep_file_tool.py:26-109``), imported the way the
reproduction imports them, so the setup is the product's and not this file's.

Two date rules shape the cases:

- The sweep cases pass a ``now`` a few days ahead, so a unit created here is stale
  under ``_unit_is_stale`` (its cutoff is ``now - 7d`` and the entries' newest time
  is their creation). That is how the reproduction on dev's tree does it.
- The Keep reader's own dates come off the filesystem, and ``_entry_time`` takes the
  newest of mtime, ctime and birthtime (``registry/keep_walk.py:16-21``). A file a
  test creates therefore cannot look older than its creation, whatever ``os.utime``
  says. Every expected leave date below is computed from that, never assumed.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.thread_lifecycle import run_retention_sweep
from tests.test_keep_file_tool import (  # noqa: F401  (fixtures and helpers)
    _file,
    _keep,
    _thread,
    db,
    on_the_test_connection,
    workspace,
)

DAY = timedelta(days=1)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sweep(db, workspace, *, days: int = 8):
    """One real sweep ``days`` from now, on a committed connection.

    ``run_retention_sweep`` refuses a connection that is inside a transaction
    (``backend/core/thread_lifecycle.py``), so every case commits first.
    """
    db.commit()
    _retire_purged_files(db)
    return run_retention_sweep(db, now=_now() + days * DAY, workspace=workspace)


def _root(workspace: Path, sid: str) -> Path:
    """A thread's own folder, resolved the way the sweep resolves it."""
    return workspace / ".threads" / sid


def _worker(db, owner: str, now: datetime) -> str:
    """A worker an earlier release purged for its age, whose folder is still to be cleaned up.

    No release purges a thread any more, so the row is written as those left it.
    """
    worker = _thread(db, "worker", parent=owner)
    db.execute(
        "UPDATE threads SET lifecycle_state='purged', purged_at=?, archived_at=?, "
        "archived_reason='dormancy', pinned=0, agent_enabled=0, "
        "created_at=?, updated_at=? WHERE id=?",
        (now.isoformat(), (now - 181 * DAY).isoformat(), (now - 400 * DAY).isoformat(),
         (now - 400 * DAY).isoformat(), worker),
    )
    db.commit()
    return worker


def _retire_purged_files(db) -> None:
    """Archive a purged worker's temporary files' identities, as the purging release did."""
    from registry import models

    for row in db.execute("SELECT id FROM threads WHERE lifecycle_state='purged'").fetchall():
        models.retire_owned_temporary(row["id"], db=db)
    db.commit()


def _state(db, sid: str) -> str:
    return db.execute("SELECT lifecycle_state FROM threads WHERE id=?", (sid,)).fetchone()[
        "lifecycle_state"]


async def _person_keeps(db, monkeypatch, path: Path, thread: str):
    """Keep one registered file through the person's Files list route.

    The route is the real one (``backend/api/registry_pane.py:88-128``) with its own
    authentication and every check intact: the caller is the seeded owner, the thread
    is the row's own owner, and the row is one that list shows. The session-scoped
    ``integration_client`` cannot carry this test, because it serves the session's
    workspace while these cases need their own (``conftest.py:337-355``).

    Only ``run_in_db`` is substituted, and that is the seam
    ``on_the_test_connection`` already substitutes for the Keep tool: the route binds
    the name at import (``api/registry_pane.py:27``), so patching
    ``infra.db_async`` alone would not reach it.
    """
    import api.registry_pane as pane_module
    from api.registry_pane import ArtifactKeepPatch, patch_artifact_keep
    from auth_fixtures import OWNER_TOKEN
    from infra import db_async
    from registry import models

    async def immediate(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(db_async, "run_in_db", immediate)
    monkeypatch.setattr(pane_module, "run_in_db", immediate)
    artifact = models.register_artifact(
        integration="local", type="document", external_id=str(path), path=str(path),
        parent_thread_id=thread, retention="ephemeral", db=db,
    )
    return await patch_artifact_keep(
        artifact["id"], OWNER_TOKEN, ArtifactKeepPatch(thread_id=thread),
    )


def _registrations(db, path: Path) -> list[tuple]:
    """What registration rows remain for one path: owner thread, state, identity state."""
    return db.execute(
        "SELECT r.parent_thread_id, r.relationship_state, i.state"
        " FROM artifact_registrations r JOIN artifact_identities i ON i.id=r.artifact_id"
        " WHERE i.path=? ORDER BY r.parent_thread_id",
        (str(path),),
    ).fetchall()


def _raise_operational(*_args, **_kwargs):
    raise sqlite3.OperationalError("the marks cannot be read")


def _warnings() -> tuple[list[str], int]:
    """Collect the warnings logged from here on; remove the sink by its id after."""
    from loguru import logger

    logged: list[str] = []
    return logged, logger.add(lambda message: logged.append(str(message)), level="WARNING")


def _break_collect_marks(monkeypatch) -> None:
    """Make the batch mark read fail, wherever a deleter reaches it from.

    Patched on the reader's own module and, once it exists, on the helper the
    deleters call, so the case holds for either import style.
    """
    import registry.keep_state as reader

    monkeypatch.setattr(reader, "collect_marks", _raise_operational)
    try:
        from core import thread_lifecycle_keep as helper
    except ImportError:
        return
    monkeypatch.setattr(helper, "collect_marks", _raise_operational, raising=False)


def _break_work_areas(monkeypatch):
    """Make the work-area snapshot fail to build, so ``WorkAreas`` is invalid.

    Returns the real function, so a case can put it back for its next sweep.
    """
    import registry.keep_areas as areas_module

    real = areas_module._repo_inventory

    def fail(*_args, **_kwargs):
        raise OSError("the work areas cannot be read")

    monkeypatch.setattr(areas_module, "_repo_inventory", fail)
    return real


def _break_repo_registrations(monkeypatch) -> None:
    """Make the registered repositories unreadable, as a moved repository does."""
    import registry.keep_areas as areas_module

    def fail(**_kwargs):
        raise OSError("the repository registrations cannot be read")

    monkeypatch.setattr(areas_module, "list_registered_repo_policies", fail)


class _OwnershipUnreadable:
    """A connection on which only the reader's person-ownership SELECT fails."""

    def __init__(self, db):
        self._db = db

    def __getattr__(self, name):
        return getattr(self._db, name)

    def execute(self, sql, *args):
        if "r.parent_thread_id=?" in sql:
            raise sqlite3.OperationalError("ownership cannot be read")
        return self._db.execute(sql, *args)


def _break_ownership(monkeypatch) -> None:
    """Make the reader's lookup of what the person owns fail with a database error.

    The work areas and the repository inventory still read, so the snapshot is
    valid when it is built and turns invalid only inside ``entries_for``.
    """
    import registry.keep_areas as areas_module

    real = areas_module.WorkAreas.__init__

    def failing(self, db, *args, **kwargs):
        real(self, db, *args, **kwargs)
        self.db = _OwnershipUnreadable(db)

    monkeypatch.setattr(areas_module.WorkAreas, "__init__", failing)


def _person_owns(db, path: Path) -> None:
    """Register ``path`` as the person's own, as the reader's own test does
    (``tests/test_file_keep.py``, the nested worktree and person file case).

    Not durable, so the sweep's older protection of durable identities is not what
    spares it.
    """
    from registry import models
    from registry.shared_principals import UI_PRINCIPAL

    models.register_artifact(
        integration="local", type="document", external_id=str(path), path=str(path),
        parent_thread_id=UI_PRINCIPAL, retention="ephemeral", db=db,
    )
    db.commit()


def _working_copy(monkeypatch, tmp_path: Path, copy: Path) -> Path:
    """Make ``copy`` a registered repository's working copy, as Git records one.

    The same setup as the reader's own test: a repository outside the workspace
    whose ``.git/worktrees/<name>/gitdir`` names the copy. Returns a file in it.
    """
    from types import SimpleNamespace

    import registry.keep_areas as areas_module

    repo = tmp_path / "repo"
    admin = repo / ".git" / "worktrees" / "linked"
    admin.mkdir(parents=True)
    copy.mkdir(parents=True, exist_ok=True)
    (admin / "gitdir").write_text(str(copy / ".git"))
    source = copy / "main.py"
    source.write_text("work in progress")
    monkeypatch.setattr(
        areas_module, "list_registered_repo_policies",
        lambda **_kwargs: [SimpleNamespace(path=repo)],
    )
    return source


def _count_work_areas(monkeypatch) -> list:
    """Count how many times a work-area reader is built during a sweep.

    Patched on the class itself, so it counts whichever way a deleter imports the
    name, and returns the list to assert on after the sweep.
    """
    import registry.keep_areas as areas_module

    built: list = []
    real = areas_module.WorkAreas.__init__

    def counting(self, *args, **kwargs):
        built.append(self)
        real(self, *args, **kwargs)

    monkeypatch.setattr(areas_module.WorkAreas, "__init__", counting)
    return built


async def test_s1_kept_by_the_tool_survives_the_sweep(db, workspace, on_the_test_connection):
    owner = _thread(db, "owner")
    kept = _file(workspace, owner, "working/trip/notes.md")

    reply = json.loads(await _keep(kept, owner, workspace))

    # The entry Keep holds is the top-level unit, the folder holding the file.
    assert reply["entry"] == str(kept.parent)
    report = _sweep(db, workspace)

    assert kept.exists(), "a kept unit must not go with the 7-day sweep"
    assert kept.parent.is_dir()
    assert report.working_trim_errors == 0


async def test_s2_kept_by_the_person_survives_the_sweep(
    db, workspace, on_the_test_connection, monkeypatch
):
    owner = _thread(db, "owner")
    kept = _file(workspace, owner, "working/trip/notes.md")

    await _person_keeps(db, monkeypatch, kept, owner)

    report = _sweep(db, workspace)

    assert kept.exists(), "the person's Keep mark must hold the unit"
    assert kept.parent.is_dir()
    assert report.working_trim_errors == 0


async def test_s3_a_lapsed_keep_is_removed(db, workspace, on_the_test_connection):
    owner = _thread(db, "owner")
    kept = _file(workspace, owner, "working/trip/notes.md")
    await _keep(kept, owner, workspace)

    report = _sweep(db, workspace, days=91)

    assert not kept.exists(), "the Keep period ended, so cleanup removes it as before"
    assert not kept.parent.exists()
    assert report.working_files_trimmed == 1


async def test_s4_an_unkept_unit_is_removed(db, workspace, on_the_test_connection):
    owner = _thread(db, "owner")
    control = _file(workspace, owner, "working/control/notes.md")

    _sweep(db, workspace)

    assert not control.exists()


async def test_s5_a_unit_holding_a_corsia_keep_file_survives(
    db, workspace, on_the_test_connection
):
    owner = _thread(db, "owner")
    marked = _file(workspace, owner, "working/marked/notes.md")
    (marked.parent / ".corsia-keep").write_text("")

    _sweep(db, workspace)

    assert marked.parent.is_dir()
    assert marked.exists()


async def test_s6_marks_that_cannot_be_read_keep_every_stale_unit(
    db, workspace, on_the_test_connection, monkeypatch
):
    owner = _thread(db, "owner")
    kept = _file(workspace, owner, "working/trip/notes.md")
    control = _file(workspace, owner, "working/control/notes.md")
    await _keep(kept, owner, workspace)
    _break_collect_marks(monkeypatch)
    logged, sink = _warnings()

    try:
        report = _sweep(db, workspace)
    finally:
        from loguru import logger

        logger.remove(sink)

    assert kept.parent.is_dir(), "an unanswered entry is never read as unkept"
    assert control.exists(), "an unanswered entry is never read as unkept"
    assert report.working_trim_errors == 2, "one count per unit left unanswered"
    assert any("the marks cannot be read" in line for line in logged), (
        "the log names why the reader could not answer"
    )


async def test_s6_an_entry_that_cannot_be_read_is_left_and_the_log_says_why(
    db, workspace, on_the_test_connection, monkeypatch
):
    import registry.keep_state as reader

    owner = _thread(db, "owner")
    unit = _file(workspace, owner, "working/trip/notes.md")

    def unreadable(*_args, **_kwargs):
        raise OSError("the entry's files cannot be listed")

    monkeypatch.setattr(reader, "keep_state", unreadable)
    logged, sink = _warnings()

    try:
        report = _sweep(db, workspace)
    finally:
        from loguru import logger

        logger.remove(sink)

    assert unit.exists(), "an entry the reader cannot read is never read as unkept"
    assert report.working_trim_errors == 1
    assert any(
        "the entry's files cannot be listed" in line and str(unit.parent) in line
        for line in logged
    ), "the log names the entry and why the reader could not answer"


async def test_s6_work_areas_that_cannot_be_read_keep_every_stale_unit(
    db, workspace, on_the_test_connection, monkeypatch
):
    owner = _thread(db, "owner")
    kept = _file(workspace, owner, "working/trip/notes.md")
    control = _file(workspace, owner, "working/control/notes.md")
    await _keep(kept, owner, workspace)
    _break_work_areas(monkeypatch)

    report = _sweep(db, workspace)

    assert kept.parent.is_dir(), "an unanswered entry is never read as unkept"
    assert control.exists(), "an unanswered entry is never read as unkept"
    assert report.working_trim_errors == 2, "one count per unit left unanswered"


async def test_s6_unreadable_repo_registrations_stop_every_removal(
    db, workspace, on_the_test_connection, monkeypatch
):
    owner = _thread(db, "owner")
    kept = _file(workspace, owner, "working/trip/notes.md")
    control = _file(workspace, owner, "working/control/notes.md")
    await _keep(kept, owner, workspace)
    _break_repo_registrations(monkeypatch)

    report = _sweep(db, workspace)

    # A registration that cannot be read is not an empty inventory: any unit could
    # be a repository's working copy, so none is removed and each one is counted.
    assert kept.parent.is_dir()
    assert control.exists(), "nothing is removed while the repositories cannot be read"
    assert report.working_files_trimmed == 0
    assert report.working_trim_errors == 2, "one count per unit left unanswered"


async def test_s6_ownership_that_cannot_be_read_keeps_every_stale_unit(
    db, workspace, on_the_test_connection, monkeypatch
):
    owner = _thread(db, "owner")
    mine = _file(workspace, owner, "working/mine/notes.md")
    control = _file(workspace, owner, "working/control/notes.md")
    _person_owns(db, mine)
    _break_ownership(monkeypatch)

    report = _sweep(db, workspace)

    # With no answer on what the person owns, an empty set of entries is not
    # "nothing is held": read that way, the person's own file would be removed.
    assert mine.exists(), "the person's file is not removed on an unread ownership"
    assert control.exists(), "nothing is removed while ownership cannot be read"
    assert report.working_files_trimmed == 0
    assert report.working_trim_errors == 2, "one count per unit left unanswered"


async def test_s8_a_repository_working_copy_is_never_trimmed(
    db, workspace, on_the_test_connection, monkeypatch, tmp_path
):
    owner = _thread(db, "owner")
    control = _file(workspace, owner, "working/control/notes.md")
    source = _working_copy(
        monkeypatch, tmp_path, _root(workspace, owner) / "working" / "copy",
    )

    report = _sweep(db, workspace)

    assert source.exists(), "a registered repository's working copy is never cleaned up"
    assert not control.exists(), "the unit beside it goes as before"
    assert report.working_files_trimmed == 1
    assert report.working_trim_errors == 0, "a protected unit is not an error"

    _sweep(db, workspace, days=400)
    assert source.exists(), "and no later sweep takes it either"


async def test_s9_the_persons_own_file_in_a_working_folder_is_never_trimmed(
    db, workspace, on_the_test_connection
):
    owner = _thread(db, "owner")
    mine = _file(workspace, owner, "working/mine/notes.md")
    control = _file(workspace, owner, "working/control/notes.md")
    _person_owns(db, mine)

    report = _sweep(db, workspace)

    assert mine.exists(), "what the person made is never cleaned up"
    assert not control.exists()
    assert report.working_files_trimmed == 1
    assert report.working_trim_errors == 0


async def test_s7_nothing_stale_reads_nothing(db, workspace, on_the_test_connection, monkeypatch):
    owner = _thread(db, "owner")
    fresh = _file(workspace, owner, "working/trip/notes.md")
    built = _count_work_areas(monkeypatch)

    _sweep(db, workspace, days=0)

    assert fresh.parent.is_dir(), "a unit inside its TTL is never a candidate"
    assert built == [], "nothing stale means nothing to ask about"


async def test_s7_stale_units_in_two_threads_are_asked_once(
    db, workspace, on_the_test_connection, monkeypatch
):
    first = _thread(db, "first")
    second = _thread(db, "second")
    one = _file(workspace, first, "working/a/notes.md")
    two = _file(workspace, second, "working/b/notes.md")
    built = _count_work_areas(monkeypatch)

    _sweep(db, workspace)

    assert not one.parent.exists() and not two.parent.exists()
    assert len(built) == 1, "one sweep asks once for every thread's stale units"


def _purged(db, workspace, owner: str, now: datetime):
    """A parent, a purged worker, and one unkept loose file in its folder."""
    worker = _worker(db, owner, now)
    root = _root(workspace, worker)
    loose = _file(workspace, worker, "loose.md")
    return worker, root, loose


async def test_p1_a_tool_keep_survives_the_purge(db, workspace, on_the_test_connection):
    now = _now()
    owner = _thread(db, "owner")
    worker, root, loose = _purged(db, workspace, owner, now)
    kept = _file(workspace, worker, "working/out/report.md")
    _file(workspace, worker, "working/tmp/x.md")
    (root / "context").mkdir(parents=True, exist_ok=True)

    # The parent keeps its worker's entry with the tool, called as the parent.
    reply = json.loads(await _keep(kept, owner, workspace))
    assert reply["entry"] == str(root / "working" / "out")

    report = _sweep(db, workspace, days=0)

    assert _state(db, worker) == "purged"
    assert kept.exists(), "the kept entry stays for its Keep period"
    assert not (root / "working" / "tmp").exists()
    assert not loose.exists()
    assert not (root / "context").exists(), "a platform entry is not a work-area entry"
    assert root.is_dir()
    assert report.purge_cleanup_errors == 0
    # Keep writes a mark and no registration, so nothing remains for this path.
    assert [tuple(row) for row in _registrations(db, kept)] == []


async def test_p2_a_person_keep_survives_the_purge(
    db, workspace, on_the_test_connection, monkeypatch
):
    now = _now()
    owner = _thread(db, "owner")
    worker, root, loose = _purged(db, workspace, owner, now)
    kept = _file(workspace, worker, "working/out/report.md")
    _file(workspace, worker, "working/tmp/x.md")
    (root / "context").mkdir(parents=True, exist_ok=True)

    await _person_keeps(db, monkeypatch, kept, worker)

    report = _sweep(db, workspace, days=0)

    assert _state(db, worker) == "purged"
    assert kept.exists(), "the person's Keep mark holds the entry"
    assert not (root / "working" / "tmp").exists()
    assert not loose.exists()
    assert not (root / "context").exists()
    assert root.is_dir()
    assert report.purge_cleanup_errors == 0
    # Recorded, not changed by this work. The row stays owned by the purged worker
    # (``rehome_on_thread_end`` skips a path inside its own folder, so the parent
    # gains none), and its identity's state is what the repair turns on: today the
    # file goes with the folder and the purge tombstones it, while a kept file that
    # survives is only archived by ``retire_owned_temporary`` and never tombstoned,
    # because tombstoning needs the file to be missing.
    assert [tuple(row) for row in _registrations(db, kept)] == [
        (worker, "owner-active", "archived"),
    ]


async def test_p3_a_lapsed_keep_lets_the_purge_finish(db, workspace, on_the_test_connection):
    now = _now()
    owner = _thread(db, "owner")
    worker, root, _loose = _purged(db, workspace, owner, now)
    kept = _file(workspace, worker, "working/out/report.md")
    await _keep(kept, owner, workspace)

    _sweep(db, workspace, days=0)
    assert _state(db, worker) == "purged"
    assert kept.exists() and root.is_dir()

    # 89 days on: the Keep period (90 days from the mark) has not ended.
    _sweep(db, workspace, days=89)
    assert kept.exists(), "the entry is still inside its Keep period"

    # 91 days on: it has, so the first sweep with nothing kept removes the folder.
    _sweep(db, workspace, days=91)
    assert not kept.exists()
    assert not root.exists(), "with nothing kept, the whole folder goes"


async def test_p4_nothing_kept_removes_the_whole_folder(db, workspace, on_the_test_connection):
    now = _now()
    owner = _thread(db, "owner")
    worker, root, _loose = _purged(db, workspace, owner, now)
    _file(workspace, worker, "working/out/report.md")

    report = _sweep(db, workspace, days=0)

    # Every candidate is unkept, so nothing has to be spared and the folder goes
    # whole in one pass, with no cleanup error counted.
    assert not root.exists()
    assert report.purge_cleanup_errors == 0


async def test_p4b_a_purged_row_with_no_folder_reads_nothing(
    db, workspace, on_the_test_connection, monkeypatch
):
    now = _now()
    owner = _thread(db, "owner")
    worker = _worker(db, owner, now)
    built = _count_work_areas(monkeypatch)

    report = _sweep(db, workspace, days=0)

    assert _state(db, worker) == "purged"
    assert built == [], "a purged row with no folder asks nothing"
    assert report.purge_cleanup_errors == 0


async def test_p4c_two_purged_folders_are_asked_about_once(
    db, workspace, on_the_test_connection, monkeypatch
):
    now = _now()
    owner = _thread(db, "owner")
    first, first_root, first_loose = _purged(db, workspace, owner, now)
    second, second_root, _second_loose = _purged(db, workspace, owner, now)
    kept = _file(workspace, first, "scratch/report.md")
    await _keep(kept, owner, workspace)
    built = _count_work_areas(monkeypatch)

    report = _sweep(db, workspace, days=0)

    assert _state(db, first) == "purged" and _state(db, second) == "purged"
    assert len(built) == 1, "one sweep asks once for every purged folder"
    assert kept.exists() and not first_loose.exists()
    assert not second_root.exists(), "a held entry in one folder holds no other folder"
    assert first_root.is_dir()
    assert report.purge_cleanup_errors == 0


async def test_p5_a_reader_error_keeps_the_folder_until_it_reads(
    db, workspace, on_the_test_connection, monkeypatch
):
    import registry.keep_areas as areas_module

    now = _now()
    owner = _thread(db, "owner")
    worker, root, loose = _purged(db, workspace, owner, now)
    out = _file(workspace, worker, "working/out/report.md")
    real = _break_work_areas(monkeypatch)

    report = _sweep(db, workspace, days=0)

    assert _state(db, worker) == "purged"
    assert loose.exists(), "an unanswered candidate is never removed"
    assert out.exists(), "an unanswered candidate is never removed"
    assert root.is_dir()
    # Two candidates: the loose file and the folder under ``working/``, one count each.
    assert report.purge_cleanup_errors == 2

    monkeypatch.setattr(areas_module, "_repo_inventory", real)
    _sweep(db, workspace, days=1)
    assert not loose.exists(), "a later sweep with the reader working finishes it"
    assert not root.exists()


async def test_p5b_ownership_that_cannot_be_read_leaves_a_purged_folder_whole(
    db, workspace, on_the_test_connection, monkeypatch
):
    now = _now()
    owner = _thread(db, "owner")
    worker, root, loose = _purged(db, workspace, owner, now)
    mine = _file(workspace, worker, "notes/mine.md")
    _person_owns(db, mine)
    _break_ownership(monkeypatch)

    report = _sweep(db, workspace, days=0)

    assert _state(db, worker) == "purged"
    assert mine.exists(), "the person's file is not removed on an unread ownership"
    assert loose.exists(), "nothing is removed while ownership cannot be read"
    # Two candidates: the loose file and ``notes``, one count each.
    assert report.purge_cleanup_errors == 2


async def test_p6_a_marker_at_the_top_of_working_keeps_its_entries(
    db, workspace, on_the_test_connection
):
    now = _now()
    owner = _thread(db, "owner")
    worker, root, _loose = _purged(db, workspace, owner, now)
    kept = _file(workspace, worker, "working/out/report.md")
    marker = root / "working" / ".corsia-keep"
    marker.write_text("")

    report = _sweep(db, workspace, days=0)

    # What happens, and why: the reader counts a ``.corsia-keep`` at an ancestor as a
    # mark dated by that file's own time (``registry/keep_state.py:92-105``), and that
    # time is the newest of mtime, ctime and birthtime
    # (``registry/keep_walk.py:16-21``). A file this test creates cannot look 181 days
    # old, so the mark is dated today and has not lapsed, and the marker is itself an
    # entry the reader keeps on its own time. Both candidates are therefore KEPT:
    # nothing is removed, no error is counted, and the folder stays.
    assert _state(db, worker) == "purged"
    assert kept.exists()
    assert marker.exists()
    assert root.is_dir()
    assert report.purge_cleanup_errors == 0

    # One day on, the protection is still there: the marker's period has not ended.
    _sweep(db, workspace, days=1)
    assert kept.exists() and marker.exists()
    assert root.is_dir()

    # 91 days on the same dates have lapsed both, so the folder goes whole.
    _sweep(db, workspace, days=91)
    assert not kept.exists()
    assert not marker.exists()
    assert not root.exists()


async def test_p7_a_partial_purge_never_follows_a_link(
    db, workspace, on_the_test_connection, tmp_path
):
    now = _now()
    owner = _thread(db, "owner")
    worker, root, _loose = _purged(db, workspace, owner, now)
    kept = _file(workspace, worker, "scratch/report.md")
    await _keep(kept, owner, workspace)
    outside = tmp_path / "outside-the-thread"
    outside.mkdir()
    theirs = outside / "theirs.md"
    theirs.write_text("not this thread's file")
    # A ``working`` that is a link is a candidate itself, never a folder to list.
    (root / "working").symlink_to(outside, target_is_directory=True)
    (root / "link").symlink_to(outside, target_is_directory=True)

    report = _sweep(db, workspace, days=0)

    assert _state(db, worker) == "purged"
    assert kept.exists(), "the kept entry makes this a partial removal"
    assert not (root / "working").is_symlink() and not (root / "link").is_symlink()
    assert theirs.exists(), "a link is unlinked, never followed"
    assert report.purge_cleanup_errors == 0


async def test_p8_a_folder_whose_status_cannot_be_read_is_left_whole(
    db, workspace, on_the_test_connection, monkeypatch
):
    now = _now()
    owner = _thread(db, "owner")
    worker, root, loose = _purged(db, workspace, owner, now)
    kept = _file(workspace, worker, "scratch/report.md")
    await _keep(kept, owner, workspace)
    real = Path.lstat

    def denied(self, *args, **kwargs):
        if self == root:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", denied)
    report = _sweep(db, workspace, days=0)
    monkeypatch.setattr(Path, "lstat", real)

    # A status read that fails is not "this is no folder": nothing is asked of the
    # reader, nothing is removed, and the sweep counts it and goes on.
    assert _state(db, worker) == "purged"
    assert kept.exists() and loose.exists()
    assert report.purge_cleanup_errors == 1

    _sweep(db, workspace, days=1)
    assert kept.exists(), "the next sweep reads the folder and spares the kept entry"
    assert not loose.exists()


def _purged_with_protected(db, workspace, monkeypatch, tmp_path):
    """A purged worker's folder holding the person's own file, a repository's working
    copy, and three things nothing protects."""
    now = _now()
    owner = _thread(db, "owner")
    worker, root, loose = _purged(db, workspace, owner, now)
    mine = _file(workspace, worker, "notes/mine.md")
    _person_owns(db, mine)
    source = _working_copy(monkeypatch, tmp_path, root / "checkout")
    scrap = _file(workspace, worker, "working/tmp/x.md")
    (root / "context").mkdir(parents=True, exist_ok=True)
    return worker, root, loose, mine, source, scrap


async def test_p9_the_persons_file_and_a_working_copy_outlive_the_purge(
    db, workspace, on_the_test_connection, monkeypatch, tmp_path
):
    worker, root, loose, mine, source, scrap = _purged_with_protected(
        db, workspace, monkeypatch, tmp_path,
    )

    report = _sweep(db, workspace, days=0)

    assert _state(db, worker) == "purged"
    assert mine.exists(), "what the person made is never cleaned up, purge included"
    assert source.exists(), "nor is a registered repository's working copy"
    assert not loose.exists() and not scrap.exists(), "the rest goes"
    assert not (root / "context").exists()
    assert sorted(child.name for child in root.iterdir()) == ["checkout", "notes"]
    assert report.purge_cleanup_errors == 0, "a protected entry is not an error"

    # No Keep period runs on these, so no later sweep finishes the folder.
    report = _sweep(db, workspace, days=400)
    assert mine.exists() and source.exists()
    assert report.purge_cleanup_errors == 0


async def test_p10_unreadable_repo_registrations_leave_a_purged_folder_whole(
    db, workspace, on_the_test_connection, monkeypatch, tmp_path
):
    worker, root, loose, mine, source, scrap = _purged_with_protected(
        db, workspace, monkeypatch, tmp_path,
    )
    _break_repo_registrations(monkeypatch)

    report = _sweep(db, workspace, days=0)

    assert _state(db, worker) == "purged"
    for left in (mine, source, loose, scrap, root / "context"):
        assert left.exists(), "nothing is removed while the repositories cannot be read"
    # One count for each of the five candidates: the loose file, ``notes``,
    # ``checkout``, ``context`` and the folder under ``working/``.
    assert report.purge_cleanup_errors == 5


async def test_p11_an_attached_file_outlives_the_purge(db, workspace, on_the_test_connection):
    now = _now()
    owner = _thread(db, "owner")
    worker, root, loose = _purged(db, workspace, owner, now)
    attached = _file(workspace, worker, "uploads/2026/photo.png")
    (root / "context").mkdir(parents=True, exist_ok=True)

    report = _sweep(db, workspace, days=0)

    assert _state(db, worker) == "purged"
    assert attached.exists(), "a file the person attached is never cleaned up"
    assert not loose.exists()
    assert [child.name for child in root.iterdir()] == ["uploads"], "only uploads stays"
    assert report.purge_cleanup_errors == 0


async def test_p12_an_uploads_folder_holding_no_file_goes_with_the_folder(
    db, workspace, on_the_test_connection
):
    now = _now()
    owner = _thread(db, "owner")
    worker, root, _loose = _purged(db, workspace, owner, now)
    (root / "uploads" / "2026").mkdir(parents=True)

    report = _sweep(db, workspace, days=0)

    assert _state(db, worker) == "purged"
    assert not root.exists(), "empty folders hold nothing the person attached"
    assert report.purge_cleanup_errors == 0


async def test_p12b_a_working_copy_in_the_platforms_own_folder_outlives_the_purge(
    db, workspace, on_the_test_connection, monkeypatch, tmp_path
):
    now = _now()
    owner = _thread(db, "owner")
    worker, root, loose = _purged(db, workspace, owner, now)
    source = _working_copy(monkeypatch, tmp_path, root / "context" / "checkout")
    (root / "skills").mkdir(parents=True, exist_ok=True)

    report = _sweep(db, workspace, days=0)

    assert _state(db, worker) == "purged"
    assert source.exists(), "a working copy is never cleaned up, wherever it sits"
    assert not loose.exists()
    assert [child.name for child in root.iterdir()] == ["context"], "the rest goes"
    assert report.purge_cleanup_errors == 0


async def test_p12c_the_persons_file_in_the_platforms_own_folder_outlives_the_purge(
    db, workspace, on_the_test_connection
):
    now = _now()
    owner = _thread(db, "owner")
    worker, root, loose = _purged(db, workspace, owner, now)
    mine = _file(workspace, worker, "context/PRIORITIES.md")
    _person_owns(db, mine)
    (root / "skills").mkdir(parents=True, exist_ok=True)

    report = _sweep(db, workspace, days=0)

    assert _state(db, worker) == "purged"
    assert mine.exists(), "what the person made is never cleaned up, wherever it sits"
    assert not loose.exists()
    assert [child.name for child in root.iterdir()] == ["context"], "the rest goes"
    assert report.purge_cleanup_errors == 0


async def test_p13_an_answer_lands_on_the_spelling_the_deleter_gave(
    db, workspace, on_the_test_connection, tmp_path
):
    """The one case that calls the deleters' own ask and not a sweep.

    Both deleters take their folders from the workspace layout, which resolves the
    workspace first, so a sweep always asks with resolved paths and the cases above
    already cover that spelling. The reader resolves what it is given and keys its
    answers by the text it was given; this pins that an answer comes back on the
    asker's own path even when that path is spelled through a link, where a
    mismatch would make a protected entry read as removable.
    """
    from core.thread_lifecycle_keep import KEPT, NOT_KEPT, PROTECTED, keep_verdicts

    owner = _thread(db, "owner")
    mine = _file(workspace, owner, "notes/mine.md")
    _person_owns(db, mine)
    kept = _file(workspace, owner, "scratch/report.md")
    await _keep(kept, owner, workspace)
    loose = _file(workspace, owner, "loose.md")
    link = tmp_path / "workspace-link"
    link.symlink_to(workspace, target_is_directory=True)
    asked = [link / path.relative_to(workspace) for path in (mine.parent, kept.parent, loose)]
    assert all(path != path.resolve() for path in asked)
    db.commit()

    verdicts = keep_verdicts(db, link, _now(), asked)

    assert verdicts == {asked[0]: PROTECTED, asked[1]: KEPT, asked[2]: NOT_KEPT}
