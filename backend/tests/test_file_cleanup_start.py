"""The one-time start: what it marks Keep, what puts it off, and that it touches nothing else.

Approved file keep and cleanup design, project owner's decisions 2026-12-01 and 2026-12-21.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys

import pytest

from core import file_cleanup_start as starter
from core.file_cleanup_state import is_activated, load_state
from infra.constants import NIGHTLY_CHECK_INTERVAL
from jobs import file_cleanup_job as job, file_cleanup_run as run
from registry.keep_areas import WorkAreas
from registry.keep_state import keep_state, rollout_date
from registry.keep_store import write_resolved_keep
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, DAY, SECOND, STARTED, agent, db, holding_folders, make_file, make_folder, removals, workspace,
)
from tests.project_ref_helpers import project_ref, select_workspace
from tests.test_file_cleanup_night import child, joined, local, state

ID = "0a1b2c3d-1111-4222-8333-444455556666"
NOW = datetime.now(timezone.utc)
CHECK = timedelta(seconds=NIGHTLY_CHECK_INTERVAL)
MARKED = ("migrated_marker", "agent", None)
FULL = {"covers": "everything"}


@pytest.fixture
def fresh(db):  # noqa: F811
    """An install where the cleanup has never started."""
    db.execute("DELETE FROM settings WHERE key='file_cleanup'")
    db.commit()
    return db


@pytest.fixture
def garden(fresh, workspace) -> Path:  # noqa: F811
    """A project folder, its row written the way the product writes it."""
    home = workspace / "projects" / "garden"
    home.mkdir(parents=True)
    fresh.execute("INSERT INTO projects(id,name,path,status,created_at,updated_at) "
                  "VALUES ('g','garden',?,'active','t','t')", (project_ref("garden"),))
    fresh.commit()
    return home


def keeps(db) -> dict[str, tuple]:  # noqa: F811
    return {row[0]: tuple(row[1:]) for row in
            db.execute("SELECT path,source,kept_by_kind,kept_by_id,kept_at FROM file_keeps")}


def marked(db) -> set[str]:  # noqa: F811
    return {path for path, row in keeps(db).items() if row[:3] == MARKED}


def started_record(db) -> dict:  # noqa: F811
    rows = db.execute(
        "SELECT attributes FROM outcome_events WHERE event_name='document.file_cleanup.started'").fetchall()
    assert len(rows) == 1
    return json.loads(rows[0][0])


def stopped_records(db) -> list[dict]:  # noqa: F811
    return [json.loads(row[0]) for row in db.execute(
        "SELECT attributes FROM outcome_events WHERE event_name='document.file_cleanup.start_stopped' ORDER BY rowid")]


def not_started(db) -> bool:  # noqa: F811
    recorded = db.execute(
        "SELECT 1 FROM outcome_events WHERE event_name='document.file_cleanup.started'").fetchone()
    return not is_activated(db) and marked(db) == set() and recorded is None


# --- what starts ---------------------------------------------------------------

def test_a_brand_new_install_starts_and_its_first_nights_do_nothing(fresh, workspace):  # noqa: F811
    run.run_once(fresh, local(STARTED), everything=True)

    assert is_activated(fresh) and keeps(fresh) == {} and state(fresh, STARTED) == (None, {})
    counts = started_record(fresh)
    assert {name: counts[name] for name in ("entries", "pointed_to", "documents", "unread", "unlisted")} == {
        "entries": 0, "pointed_to": 0, "documents": 0, "unread": 0, "unlisted": 0}
    assert stopped_records(fresh) == []
    for night in range(1, 20):
        run.run_once(fresh, local(STARTED + night * DAY), everything=True)
        status, result = state(fresh, STARTED + night * DAY)
        assert status == "ok" and result["removed"] == 0


def test_the_run_that_starts_removes_nothing_and_a_second_start_changes_nothing(fresh, agent):  # noqa: F811
    file = make_file(agent / "working" / "old.txt")
    later = local(STARTED + 60 * DAY)

    run.run_once(fresh, later, everything=True)
    before = (load_state(fresh), rollout_date(fresh), keeps(fresh))

    assert file.exists() and state(fresh, later) == (None, {}) and removals(fresh) == []
    assert starter.start(fresh, later + DAY, everything=True) is False
    assert (load_state(fresh), rollout_date(fresh), keeps(fresh)) == before
    assert datetime.fromisoformat(before[1]) == later


def test_only_the_normal_check_starts_it(fresh, agent):  # noqa: F811
    now = local(STARTED)
    assert run.needs_worker(fresh, now, everything=True)
    assert not run.needs_worker(fresh, now, recovery_only=True, everything=True)
    run.run_once(fresh, now, recovery_only=True, everything=True)
    assert not_started(fresh)


@pytest.mark.parametrize("stop", ["one document read", "documents read", "keeps written", "start recorded"])
def test_a_stop_at_any_point_leaves_nothing_and_the_next_check_starts(fresh, workspace, agent, stop):  # noqa: F811
    named = make_file(agent / "scratch" / "named.md")
    promised = make_file(agent / "scratch" / "promised.md")
    write_resolved_keep(str(promised), kind="agent", by_id=AGENT, source="manual", db=fresh, at=NOW.isoformat())
    make_file(workspace / "shared" / "page.md", f"See .threads/{AGENT}/scratch/named.md")
    make_file(workspace / "context" / "page.md", f"See .threads/{AGENT}/scratch/named.md")
    before, now = keeps(fresh), local(STARTED)

    joined(child(fresh, workspace, "night", now=now.isoformat(), stop=stop, everything=True), code=86)
    assert not_started(fresh) and keeps(fresh) == before

    joined(child(fresh, workspace, "night", now=now.isoformat(), everything=True))
    assert is_activated(fresh) and marked(fresh) == {str(named)}
    assert set(keeps(fresh)) == {str(named), str(promised), str(agent / "scratch")}


def test_listing_and_reading_hold_no_lock_and_no_old_view_of_the_database(
        fresh, workspace, agent, monkeypatch):  # noqa: F811
    """It takes minutes on a large install, and everyone else writes meanwhile."""
    make_file(agent / "scratch" / "a.md")
    make_file(workspace / "shared" / "page.md", f".threads/{AGENT}/scratch/a.md")
    seen = []
    path = fresh.execute("PRAGMA database_list").fetchone()[2]
    other = sqlite3.connect(path, timeout=0, isolation_level=None)

    def watched(name, step):
        def run_step(*args):
            assert not fresh.in_transaction
            other.execute("INSERT INTO settings(key,value,updated_at) VALUES (?,'1','t')", (f"written during {name}",))
            # Busy when any connection still reads from an older view.
            assert other.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
            seen.append(name)
            return step(*args)
        return run_step

    for name in ("work_folders", "list_entries", "_read"):
        monkeypatch.setattr(starter, name, watched(name, getattr(starter, name)))
    try:
        assert starter.start(fresh, NOW, everything=True)
    finally:
        other.close()
    assert seen == ["work_folders", "list_entries", "_read"]


@pytest.mark.asyncio
async def test_the_app_hands_the_start_to_its_child_and_never_runs_it_itself(fresh, monkeypatch):
    launched = []

    async def launch(recovery_only):
        launched.append(recovery_only)

    monkeypatch.setattr(job, "_launch", launch)
    monkeypatch.setattr(job, "_TASK", None)
    monkeypatch.setattr(run, "start", lambda *_: pytest.fail("the start ran in the app"))
    await job.start_if_due(recovery_only=True)
    assert launched == [] and job._TASK is None
    await job.start_if_due()
    await job._TASK
    assert launched == [False] and not_started(fresh)


# --- what puts it off -------------------------------------------------------------

@pytest.mark.parametrize("broken", ["the project list", "a repository", "documents", "instructions", "every agent"])
def test_what_cannot_be_read_puts_the_start_off(fresh, workspace, agent, garden, broken):  # noqa: F811
    make_file(agent / "scratch" / "a.md")
    make_file(workspace / "shared" / "page.md", f".threads/{AGENT}/scratch/a.md")
    make_file(agent / "context" / "notes.md")
    locked = {"documents": workspace / "shared", "instructions": agent / "context",
              "every agent": workspace / ".threads"}.get(broken)
    if broken == "the project list":
        fresh.execute("ALTER TABLE projects RENAME TO projects_away")
    elif broken == "a repository":
        (workspace / "repo").mkdir()  # Registered, and without its Git folder.
        fresh.execute("INSERT INTO project_repo_policies(project_id,repo_name,repo_path) VALUES ('g','repo',?)",
                      (str(workspace / "repo"),))
        fresh.commit()
    else:
        locked.chmod(0)
    try:
        assert starter.start(fresh, NOW, everything=True) is False and not_started(fresh)
        first = {**FULL, "reason": "documents", "unlisted": 1} if locked else {**FULL, "reason": "inventory"}
        assert stopped_records(fresh) == [first]
        assert starter.start(fresh, NOW, everything=True) is False and stopped_records(fresh) == [first]
        # Only an attempt that went as far as listing and reading waits for the next day.
        assert run.needs_worker(fresh, NOW, everything=True) is (locked is None)
        assert run.needs_worker(fresh, NOW + DAY, everything=True)
        assert starter.start(fresh, NOW + DAY, everything=True) is False and stopped_records(fresh) == [first, first]
    finally:
        if broken == "the project list":
            fresh.execute("ALTER TABLE projects_away RENAME TO projects")
        elif broken == "a repository":
            fresh.execute("DELETE FROM project_repo_policies")
        else:
            locked.chmod(0o755)
        fresh.commit()
    assert starter.start(fresh, NOW, everything=True) and marked(fresh) == {str(agent / "scratch" / "a.md")}


def test_a_start_that_stopped_after_listing_is_tried_again_the_next_day(
        fresh, workspace, agent, monkeypatch):  # noqa: F811
    entry = make_file(agent / "scratch" / "a.md")
    page = make_file(workspace / "shared" / "page.md", f".threads/{AGENT}/scratch/a.md")
    noon, listings, list_all = local(STARTED), [], starter.list_entries
    monkeypatch.setattr(starter, "list_entries", lambda *args: listings.append(1) or list_all(*args))
    page.parent.chmod(0)
    try:
        run.run_once(fresh, noon, everything=True)
        for check in range(1, 21):
            assert not run.needs_worker(fresh, noon + check * CHECK, everything=True)
            run.run_once(fresh, noon + check * CHECK, everything=True)
    finally:
        page.parent.chmod(0o755)
    midnight = local(STARTED + DAY, time(0))
    assert not run.needs_worker(fresh, midnight - SECOND, everything=True) and not_started(fresh) and len(listings) == 1
    run.run_once(fresh, midnight, everything=True)
    assert is_activated(fresh) and marked(fresh) == {str(entry)} and len(listings) == 2


def test_a_start_that_stopped_before_listing_is_tried_at_the_next_check(fresh, workspace, agent):  # noqa: F811
    """And one stopped after listing later that day still waits for the next: each has its own record."""
    make_file(workspace / "shared" / "page.md")
    noon, early, late = local(STARTED), {**FULL, "reason": "inventory"}, {**FULL, "reason": "documents", "unlisted": 1}
    fresh.execute("ALTER TABLE projects RENAME TO projects_away")
    fresh.commit()
    try:
        for check in range(3):
            run.run_once(fresh, noon + check * CHECK, everything=True)
            assert run.needs_worker(fresh, noon + (check + 1) * CHECK, everything=True)
            assert stopped_records(fresh) == [early]
    finally:
        fresh.execute("ALTER TABLE projects_away RENAME TO projects")
        fresh.commit()
    (workspace / "shared").chmod(0)
    try:
        run.run_once(fresh, noon + 3 * CHECK, everything=True)
    finally:
        (workspace / "shared").chmod(0o755)
    assert stopped_records(fresh) == [early, late] and not run.needs_worker(fresh, noon + 4 * CHECK, everything=True)
    run.run_once(fresh, noon + 4 * CHECK, everything=True)
    assert not_started(fresh)
    run.run_once(fresh, noon + DAY, everything=True)
    assert is_activated(fresh)


def test_an_inventory_lost_after_listing_waits_for_the_next_day(fresh, agent, monkeypatch):  # noqa: F811
    def lose_it(_db, areas, *_args):
        areas.valid = False

    with monkeypatch.context() as patch:
        patch.setattr(starter, "Standing", lose_it)
        run.run_once(fresh, local(STARTED), everything=True)
    assert stopped_records(fresh) == [{**FULL, "reason": "inventory"}]
    assert not run.needs_worker(fresh, local(STARTED), everything=True)
    run.run_once(fresh, local(STARTED) + DAY, everything=True)
    assert is_activated(fresh)


@pytest.mark.asyncio
@pytest.mark.parametrize("ending, waits", [("kill -9 $$", True), ("exit 1", False), ("exit 0", False)])
async def test_a_start_whose_process_died_waits_for_the_next_day(fresh, tmp_path, monkeypatch, ending, waits):
    """A process that ends by itself has recorded what stopped it, or ended because the app did."""
    script = tmp_path / "ends"
    script.write_text(f"#!/bin/sh\n{ending}\n")
    script.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(script))
    now = datetime.now().astimezone()
    await job._launch(False)
    assert stopped_records(fresh) == ([{"covers": "finished_helpers", "reason": "crashed"}] if waits else [])
    assert run.needs_worker(fresh, now) is not waits and run.needs_worker(fresh, now + DAY)


def test_every_folder_of_documents_that_cannot_be_listed_is_counted(fresh, workspace, agent):  # noqa: F811
    locked = [make_file(folder / "page.md").parent for folder in (
        workspace / "shared", workspace / "skills", agent / "context")]
    for folder in locked:
        folder.chmod(0)
    try:
        assert starter.start(fresh, NOW, everything=True) is False
    finally:
        for folder in locked:
            folder.chmod(0o755)
    assert stopped_records(fresh) == [{**FULL, "reason": "documents", "unlisted": 3}]


def test_a_start_that_fails_is_recorded_and_leaves_nothing_else(fresh, workspace, agent, monkeypatch):  # noqa: F811
    make_file(agent / "scratch" / "a.md")
    make_file(workspace / "shared" / "page.md", f".threads/{AGENT}/scratch/a.md")
    with monkeypatch.context() as patch:
        patch.setattr(starter, "activate", lambda *_, **__: (_ for _ in ()).throw(RuntimeError("no")))
        with pytest.raises(RuntimeError, match="no"):
            starter.start(fresh, NOW, everything=True)
    assert not_started(fresh) and stopped_records(fresh) == [{**FULL, "reason": "failed"}]
    assert starter.start(fresh, NOW, everything=True)


def test_a_work_area_that_cannot_be_listed_is_counted_and_the_rest_starts(fresh, workspace, agent):  # noqa: F811
    entry = make_file(agent / "scratch" / "a.md")
    make_file(agent / "working" / "b.md")
    make_file(workspace / "shared" / "page.md", f".threads/{AGENT}/scratch/a.md and .threads/{AGENT}/working/b.md")
    (agent / "working").chmod(0)
    try:
        assert starter.start(fresh, NOW, everything=True)
    finally:
        (agent / "working").chmod(0o755)
    counts = started_record(fresh)
    assert marked(fresh) == {str(entry)} and stopped_records(fresh) == []
    assert (counts["entries"], counts["pointed_to"], counts["unread"], counts["unlisted"]) == (1, 1, 0, 1)


def test_one_document_that_cannot_be_read_is_counted_and_the_rest_are_followed(fresh, workspace, agent):  # noqa: F811
    entry = make_file(agent / "scratch" / "a.md")
    make_file(workspace / "shared" / "a.md", f".threads/{AGENT}/scratch/a.md")
    locked = make_file(workspace / "shared" / "b.md")
    inner = make_file(workspace / "shared" / "inner" / "c.md").parent
    locked.chmod(0)
    inner.chmod(0)
    try:
        assert starter.start(fresh, NOW, everything=True)
    finally:
        locked.chmod(0o644)
        inner.chmod(0o755)
    counts = started_record(fresh)
    assert marked(fresh) == {str(entry)}
    assert (counts["documents"], counts["unread"], counts["entries"], counts["pointed_to"]) == (1, 2, 1, 1)


# --- what is pointed to -------------------------------------------------------------

def test_a_page_that_lists_folders_keeps_each_item_and_never_a_work_folder(fresh, garden):
    short, other = ID[:8], "9f8e7d6c"
    one, two = (garden / ".threads" / name for name in (short, other))
    kept = [make_folder(one / "scratch" / "study"), make_file(one / "scratch" / "notes.md"),
            make_folder(one / "scripts"), make_file(two / "PLAN.md"), make_folder(two / "working" / "drafts")]
    make_folder(two / "working" / "unnamed")
    make_folder(two / "unnamed")
    make_file(garden / "shared" / "team" / "keep-list.md", "\n".join([
        "# Folders to keep", "", f"- `.threads/{short}/scratch`", f"- `.threads/{short}/scripts`",
        f"- `.threads/{other}/PLAN.md`", f"- `.threads/{other}/working/drafts`", "",
        "| Folder | Size |", "|---|---|", f"| `.threads/{short}/scratch` | 4.89 GiB |"]))

    assert starter.start(fresh, NOW, everything=True)

    assert marked(fresh) == set(map(str, kept)) == set(keeps(fresh))
    assert {row[3] for row in keeps(fresh).values()} == {NOW.isoformat()}
    later = make_file(one / "scratch" / "made-later.md")
    assert not keep_state(later, fresh, NOW, areas=WorkAreas(fresh))["kept"]


@pytest.mark.parametrize("place", ["shared/a/page.md", "context/PROJECT.md", "skills/tidy/SKILL.md"])
@pytest.mark.parametrize("where", ["workspace", "project"])
def test_shared_documents_instructions_and_skills_are_all_read(
        fresh, workspace, garden, place, where):  # noqa: F811
    entry = make_folder(garden / ".threads" / ID / "scratch" / "study")
    make_file((workspace if where == "workspace" else garden) / place,
              f"Results: {garden}/.threads/{ID}/scratch/study/sub/result.txt.")
    assert starter.start(fresh, NOW, everything=True) and marked(fresh) == {str(entry)}


def test_only_documents_and_whole_skills_are_read(fresh, workspace, garden):  # noqa: F811
    scratch = garden / ".threads" / ID / "scratch"
    pages = {"shared/a/page.md": True, "shared/notes.TXT": True, "context/PROJECT.md": True,
             "shared/site/index.html": True, "context/OLD.HTM": True,
             "skills/tidy/scripts/run.py": True, "skills/tidy/table.json": True,
             "shared/a/run.log": False, "shared/a/trace.json": False, "shared/a/tool.py": False,
             "shared/a/.assets/README.md": False, "shared/node_modules/x/README.md": False,
             "shared/__pycache__/page.md": False, "shared/.page.md": False,
             "skills/tidy/.pytest_cache/README.md": False}
    read = set()
    for number, (page, is_read) in enumerate(pages.items()):
        entry = make_file(scratch / f"item-{number}.md")
        make_file(garden / page, str(entry))
        if is_read:
            read.add(str(entry))
    linked = make_file(scratch / "chart.png")
    (garden / "shared" / "chart.png").symlink_to(linked)  # A link says where it leads, whatever its type.

    assert starter.start(fresh, NOW, everything=True) and marked(fresh) == {*read, str(linked)}


def test_a_web_page_keeps_what_it_links_to(fresh, garden):
    scratch = garden / ".threads" / ID / "scratch"
    linked, spaced = make_file(scratch / "chart.png"), make_file(scratch / "two words.csv")
    make_file(garden / "shared" / "report.html",
              f'<p><img src="../.threads/{ID}/scratch/chart.png">'
              f"<a href='/files{garden}/.threads/{ID}/scratch/two%20words.csv'>data</a></p>")
    make_file(scratch / "unnamed.md")
    assert starter.start(fresh, NOW, everything=True) and marked(fresh) == {str(linked), str(spaced)}


def test_an_agents_own_instructions_and_skills_are_read_and_its_captures_are_not(fresh, garden):
    home = garden / ".threads" / ID
    kept = [make_file(home / "scratch" / "from-instructions.md"), make_file(home / "working" / "from-skill.md")]
    captured = make_file(home / "scratch" / "from-capture.md")
    make_file(home / "context" / "RESPONSIBILITY.md", "Read scratch/from-instructions.md first.")
    make_file(home / "skills" / "tidy" / "SKILL.md", "Then open `working/from-skill.md`.")
    make_file(home / "context" / "captures" / "note.md", f"scratch/from-capture.md and {captured}")
    make_file(home / "scratch" / "itself.md", f"{captured}")  # A work file is no instruction.

    assert starter.start(fresh, NOW, everything=True) and marked(fresh) == set(map(str, kept))


def test_a_link_counts_where_it_leads_and_no_link_out_of_a_work_area_is_followed(
        fresh, workspace, agent, tmp_path):  # noqa: F811
    outside = make_folder(tmp_path / "outside")
    page = make_file(agent / "scratch" / "page.md", f".threads/{AGENT}/scratch/second.md")
    second = make_file(agent / "scratch" / "second.md")
    folder = make_folder(agent / "scratch" / "folder")
    link = agent / "scratch" / "link"
    link.symlink_to(outside)
    (workspace / "shared").mkdir()
    (workspace / "shared" / "page.md").symlink_to(page)
    (workspace / "shared" / "folder").symlink_to(folder)
    make_file(workspace / "shared" / "list.md", f".threads/{AGENT}/scratch/link/top.txt, .threads/{AGENT}/scratch/gone")

    assert starter.start(fresh, NOW, everything=True)
    # The link itself is an entry; what it leads to is not.
    assert marked(fresh) == {str(path) for path in (page, second, folder, link)} == set(keeps(fresh))


def test_a_path_across_two_readings_of_a_long_document_is_found_and_no_binary_is_read(
        fresh, workspace, agent, monkeypatch):  # noqa: F811
    monkeypatch.setattr(starter, "_CHUNK", 64)
    monkeypatch.setattr(starter, "REACH", 128)
    entries = [make_file(agent / "scratch" / f"item-{number}.md") for number in range(20)]
    make_file(workspace / "shared" / "long.md", "".join(
        f"{'x' * (number * 7)} .threads/{AGENT}/scratch/{path.name}\n" for number, path in enumerate(entries)))
    unnamed = make_file(agent / "scratch" / "unnamed.md")
    binary = make_file(workspace / "shared" / "data.bin")
    binary.write_bytes(b"\0" + f".threads/{AGENT}/scratch/{unnamed.name}".encode())

    assert starter.start(fresh, NOW, everything=True) and marked(fresh) == set(map(str, entries))


# --- an old promise ------------------------------------------------------------------

def test_a_keep_an_agent_made_inside_scratch_holds_its_whole_scratch_until_it_would_have_ended(
        fresh, workspace, agent):  # noqa: F811
    old, newer = ((NOW - days * DAY).isoformat() for days in (80, 50))
    first, second = make_file(agent / "scratch" / "first.md"), make_file(agent / "scratch" / "deep" / "second.md")
    for path, at in ((first, old), (second, newer)):
        write_resolved_keep(str(path), kind="agent", by_id=AGENT, source="manual", db=fresh, at=at)
    # Also pointed to: the mark made now replaces the old one, and must not hide its promise.
    make_file(workspace / "shared" / "page.md", f".threads/{AGENT}/scratch/first.md .threads/{AGENT}/scratch/deep")

    assert starter.start(fresh, NOW, everything=True)

    rows = keeps(fresh)
    assert rows[str(agent / "scratch")] == ("manual", "agent", AGENT, newer)
    assert rows[str(first)] == (*MARKED, NOW.isoformat())


@pytest.mark.parametrize("kind, source, place", [
    ("person", "manual", "scratch/a.md"), ("agent", "message", "scratch/a.md"),
    ("agent", "manual", "working/a.md"), ("agent", "manual", "tools/a.md"),
])
def test_other_keeps_hold_only_what_they_are_on(fresh, agent, kind, source, place):  # noqa: F811
    path = make_file(agent / place)
    make_file(agent / "scratch" / "other.md")
    write_resolved_keep(str(path), kind=kind, by_id=None, source=source, db=fresh, at=NOW.isoformat())
    assert starter.start(fresh, NOW, everything=True) and set(keeps(fresh)) == {str(path)}


# --- only its own workspace ------------------------------------------------------------

def _contents(root: Path) -> dict[str, bytes | None]:
    return {str(path): path.read_bytes() if path.is_file() else None for path in sorted(root.rglob("*"))}


@pytest.mark.parametrize("project_path", ["written from the workspace", "absolute"])
def test_a_copied_database_marks_and_removes_nothing_in_the_install_it_came_from(
        fresh, workspace, garden, tmp_path, monkeypatch, project_path):  # noqa: F811
    """The copy still holds the first install's absolute paths, and both have the same agents and documents."""
    home = garden / ".threads" / ID
    for name in ("scratch/named", "scratch/kept", "working/due"):
        make_folder(home / name)
    make_file(garden / "shared" / "page.md", f"{home}/scratch/named")
    write_resolved_keep(str(home / "scratch" / "kept"), kind="agent", by_id=ID, source="manual", db=fresh,
                        at=NOW.isoformat())
    if project_path == "absolute":
        fresh.execute("UPDATE projects SET path=? WHERE id='g'", (str(garden),))
        fresh.commit()
    second = (tmp_path / "second").resolve()
    shutil.copytree(workspace, second)
    select_workspace(monkeypatch, second)
    before, rows = _contents(workspace), keeps(fresh)

    started = starter.start(fresh, everything=True)

    new = {path for path, row in keeps(fresh).items() if rows.get(path) != row}
    assert all(Path(path).is_relative_to(second) for path in new)
    left: dict[str, int] = {}  # Read every night: a removal's record itself ends after 30 days.
    for night in range(1, 100):
        run.run_once(fresh, local(STARTED + night * DAY), everything=True)
        left.update({path: night for path in removals(fresh) if path not in left})
    assert _contents(workspace) == before and holding_folders(workspace) == []
    assert all(Path(path).is_relative_to(second) for path in left)
    if project_path != "absolute":
        copy = second / "projects" / "garden" / ".threads" / ID
        assert started and new == {str(copy / "scratch" / "named")}
        assert set(left) == {str(copy / name) for name in ("scratch/named", "scratch/kept", "working/due")}
        assert min(left.values()) >= 14 and left[str(copy / "scratch" / "named")] >= 90


# --- the marks other readers see ---------------------------------------------------------

def test_a_mark_reaches_answers_already_worked_out(fresh, workspace, agent):  # noqa: F811
    entry, other = make_file(agent / "scratch" / "a.md"), make_file(agent / "scratch" / "b.md")
    for path in (entry, other):
        fresh.execute("INSERT INTO file_keep_entry_facts(path,root,in_work_area,kept,newest,computed_at) "
                      "VALUES (?,?,1,0,1.0,'t')", (str(path), str(agent / "scratch")))
    fresh.commit()
    generation = fresh.execute("SELECT value FROM file_keep_generation").fetchone()[0]
    make_file(workspace / "shared" / "page.md", f".threads/{AGENT}/scratch/a.md")

    assert starter.start(fresh, NOW, everything=True)

    assert dict(fresh.execute("SELECT path, kept FROM file_keep_entry_facts").fetchall()) == {
        str(entry): 1, str(other): 0}
    assert fresh.execute("SELECT value FROM file_keep_generation").fetchone()[0] > generation
    answer = keep_state(entry, fresh, NOW, areas=WorkAreas(fresh))
    assert answer["kept"] and answer["kept_at"] == NOW


def test_a_pipe_among_the_documents_does_not_hold_the_start_up(fresh, workspace):  # noqa: F811
    (workspace / "shared").mkdir()
    os.mkfifo(workspace / "shared" / "pipe")
    assert starter.start(fresh, NOW, everything=True)
