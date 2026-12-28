"""One reading of the registry serves many removals, and stops serving when anything in it changes.

The cost is tested by counting database steps and compared names, never by time.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest

from core import file_cleanup as cleanup, file_cleanup_registry, file_cleanup_remove as remover
from core.thread_lifecycle_keep import UNKNOWN
from infra import path_resolve
from registry import path_spelling
from registry.keep_store import write_keep
from registry.ownership import rehome_artifact
from registry.shared_principals import UI_PRINCIPAL
from tests.cleanup_script_helpers import register_script
from tests.file_cleanup_helpers import (  # noqa: F401  (fixtures)
    AGENT, MOMENTS, SOON, agent, at, db, holding_folders, make_file, make_folder, register, removals, state_of,
    workspace,
)
from tests.registry_helpers import make_thread
from tools.action_drafts import create_draft


# --- what is committed before the record --------------------------------------

def _repository(db, workspace: Path) -> Path:  # noqa: F811
    """A repository on the disk, in a project, not registered yet."""
    home = workspace / "projects" / "example"
    home.mkdir(parents=True)
    db.execute("INSERT INTO projects(id,name,path,status,created_at,updated_at) "
               "VALUES ('p','example',?,'active','t','t')", (str(home),))
    db.commit()
    (workspace / "repo" / ".git").mkdir(parents=True)
    return workspace / "repo"


def _register_repository(db, repo: Path) -> None:  # noqa: F811
    db.execute("INSERT INTO project_repo_policies(project_id,repo_name,repo_path) VALUES ('p','repo',?)", (str(repo),))
    db.commit()


def _working_copy(repo: Path, folder: Path) -> None:
    make_file(repo / ".git" / "worktrees" / "copy" / "gitdir", str(folder / ".git"))


def _add_project(db, home: Path) -> None:  # noqa: F811
    db.execute("INSERT INTO projects(id,name,path,status,created_at,updated_at) "
               "VALUES ('q','inside',?,'active','t','t')", (str(home),))
    db.commit()


@pytest.mark.parametrize("moment", MOMENTS)
@pytest.mark.parametrize("what", ["a registration", "a hand-over", "a repository", "a waiting draft", "a script"])
def test_whatever_is_committed_before_the_record_stops_the_removal(
        db, workspace, agent, at, what, moment):  # noqa: F811
    entry = make_folder(agent / "draft")  # A loose entry, where registrations count.
    page = entry / "top.txt"
    artifact = register(db, page)
    thread, repo = make_thread(db), _repository(db, workspace)
    _working_copy(repo, entry / "sub")
    db.commit()
    ran = at(moment, {
        "a registration": lambda: register(db, entry / "sub" / "result.txt", retention="durable"),
        "a hand-over": lambda: (rehome_artifact(
            integration="local", type="document", external_id=str(page), new_owner_thread_id=UI_PRINCIPAL,
            actor_thread_id=AGENT, authority="owner", reason="handed over", source_path="test", db=db), db.commit()),
        "a repository": lambda: _register_repository(db, repo),
        "a waiting draft": lambda: create_draft(thread, "email", str(page.relative_to(workspace)), b"work", db=db),
        "a script": lambda: register_script(db, thread, page),
    }[what])

    report = cleanup.run_cleanup(db, now=SOON)

    assert ran and page.read_text() == "work" and (entry / "sub" / "result.txt").exists()
    assert report.removed == report.refused == report.unread == [] and removals(db) == []
    if what in ("a waiting draft", "a script") and moment == "as the lock is taken":
        assert report.kept == report.put_back == [entry]
    else:
        assert report.kept + report.put_back == [entry]
    assert state_of(db, artifact) == "active" and holding_folders(agent) == []


@pytest.mark.parametrize("moment", MOMENTS)
def test_a_project_added_inside_an_entry_stops_the_removal(db, workspace, agent, at, moment):  # noqa: F811
    """Only where ``projects/`` itself leads into the entry. Moved aside, the project's folder cannot be found."""
    entry = make_folder(agent / "draft")
    (entry / "sub" / "inside").mkdir()
    (workspace / "projects").symlink_to(entry / "sub", target_is_directory=True)
    ran = at(moment, lambda: _add_project(db, workspace / "projects" / "inside"))

    report = cleanup.run_cleanup(db, now=SOON)

    assert ran and (entry / "top.txt").read_text() == "work" and (entry / "sub" / "inside").is_dir()
    assert report.removed == report.refused == [] and removals(db) == [] and holding_folders(agent) == []
    if moment == "as the lock is taken":
        assert report.kept == report.put_back == [entry] and report.unread == []
    else:
        assert report.kept + report.put_back == [entry] and report.unread == report.put_back


def test_a_project_moved_as_the_lock_is_taken_puts_the_entry_back(db, workspace, agent, at):  # noqa: F811
    entry = make_folder(agent / "draft")
    _repository(db, workspace)
    old = workspace / "projects" / "example"
    new = old.with_name("moved")

    def move_project():
        old.rename(new)
        db.execute("UPDATE projects SET path=? WHERE id='p'", (str(new),))
        db.commit()

    ran = at("as the lock is taken", move_project)
    report = cleanup.run_cleanup(db, now=SOON)

    assert ran and new.is_dir() and (entry / "top.txt").read_text() == "work"
    assert report.kept == report.put_back == [entry]
    assert report.removed == report.refused == report.unread == removals(db) == []


@pytest.mark.parametrize("moment", ["after the move", "after the last walk", "as the lock is taken"])
def test_an_identity_nothing_has_registered_yet_leaves_with_its_file(db, agent, at, moment):  # noqa: F811
    """It raises no generation, so the newest identity is part of what a reading is checked by."""
    entry = make_folder(agent / "working" / "draft")
    register(db, entry / "top.txt")

    def insert() -> None:
        row = dict(db.execute("SELECT * FROM artifact_identities").fetchone())
        path = str(entry / "sub" / "result.txt")
        row.update(id="bare", external_id=path, path=path)
        before = db.execute("SELECT value FROM file_keep_generation").fetchone()[0]
        db.execute(f"INSERT INTO artifact_identities({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                   tuple(row.values()))
        db.commit()
        assert db.execute("SELECT value FROM file_keep_generation").fetchone()[0] == before

    ran = at(moment, insert)

    report = cleanup.run_cleanup(db, now=SOON)

    assert ran and report.removed == [entry] and state_of(db, "bare") == "tombstone"


def test_a_working_copy_git_lists_after_the_reading_is_kept(db, workspace, agent, at):  # noqa: F811
    """Git's list is a file: no database change says that it moved."""
    entries = [make_folder(agent / "working" / name) for name in ("one", "two")]
    repo = _repository(db, workspace)
    _register_repository(db, repo)
    later: list[Path] = []

    def list_the_other() -> None:
        later.extend(entry for entry in entries if entry.exists())
        _working_copy(repo, later[0] / "sub")

    at("after the last walk", list_the_other)

    report = cleanup.run_cleanup(db, now=SOON)

    (kept,) = later
    assert report.kept == [kept] and (kept / "top.txt").exists()
    assert report.removed == [entry for entry in entries if entry != kept]


def test_a_repository_that_goes_missing_after_the_reading_holds_linked_copies(db, workspace, agent, at):  # noqa: F811
    """Its folder is no row either: the reading made while it could list its copies stops counting."""
    entries = [make_folder(agent / "working" / name) for name in ("one", "two")]
    for entry in entries:  # In a package cache: anywhere else a copy never becomes due.
        make_file(entry / "sub" / "CACHEDIR.TAG")
        make_file(entry / "sub" / "copy" / ".git", "gitdir: /elsewhere/.git/worktrees/copy")
    repo = _repository(db, workspace)
    _register_repository(db, repo)
    ran = at("after the last walk", lambda: (repo / ".git").rmdir())

    report = cleanup.run_cleanup(db, now=SOON)

    assert ran and report.removed == removals(db) == []
    assert len(report.put_back) == 1, "the one already moved aside comes back"
    assert all((entry / "top.txt").exists() and (entry / "sub" / "copy" / ".git").exists() for entry in entries)


# --- when the registry cannot be settled --------------------------------------

def test_a_registry_that_keeps_changing_is_read_until_it_holds_still(db, agent, monkeypatch):  # noqa: F811
    entry = make_file(agent / "working" / "draft.md")
    artifact = register(db, entry)
    real, tries = remover.write_transaction, []

    @contextmanager
    def changed_first(*args, **kwargs):
        tries.append(len(tries) < 5 and register(db, agent / "working" / f"other-{len(tries)}.md"))
        with real(*args, **kwargs) as connection:
            yield connection

    monkeypatch.setattr(remover, "write_transaction", changed_first)

    report = cleanup.run_cleanup(db, now=SOON)

    assert len(tries) == 6 and report.removed == [entry] and report.put_back == report.unread == report.refused == []
    assert removals(db) == [str(entry)] and state_of(db, artifact) != "active"
    assert not entry.exists() and holding_folders(agent) == []


def test_a_reading_that_failed_is_not_kept_for_the_next_entry(db, agent, monkeypatch):  # noqa: F811
    entries = {make_file(agent / "working" / name) for name in ("one.md", "two.md")}
    real, asked = file_cleanup_registry.keep_verdicts, []

    def fails_once(db, workspace, now, paths, **kwargs):  # noqa: F811
        asked.append(paths)
        return dict.fromkeys(paths, UNKNOWN) if len(asked) == 1 else real(db, workspace, now, paths, **kwargs)

    monkeypatch.setattr(file_cleanup_registry, "keep_verdicts", fails_once)

    report = cleanup.run_cleanup(db, now=SOON)

    (unread,), (removed,) = report.unread, report.removed
    assert {unread, removed} == entries and unread.exists() and not removed.exists()


# --- what a removal costs -----------------------------------------------------

def _fill(db, workspace: Path, start: int, stop: int) -> None:  # noqa: F811
    """Add registered, kept documents elsewhere in the workspace, copied from one real registration."""
    seed = register(db, workspace / "shared" / f"seed-{start}.md", retention="durable")
    identity = dict(db.execute("SELECT * FROM artifact_identities WHERE id=?", (seed,)).fetchone())
    registration = dict(db.execute("SELECT * FROM artifact_registrations WHERE artifact_id=?", (seed,)).fetchone())
    for number in range(start, stop):
        path = str(workspace / "shared" / f"document-{number}.md")
        for table, row in (
            ("artifact_identities", {**identity, "id": f"i{number}", "external_id": path, "path": path}),
            ("artifact_registrations", {**registration, "id": f"r{number}", "artifact_id": f"i{number}"}),
            ("file_keeps", {"path": path, "kept_at": SOON.isoformat(), "kept_by_kind": "person", "source": "manual"}),
        ):
            db.execute(f"INSERT INTO {table}({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                       tuple(row.values()))
    db.commit()


def _mark(db, entry: Path, _artifact: str) -> None:  # noqa: F811
    write_keep(entry, kind="person", by_id="user", source="manual", db=db, at=SOON.isoformat())


def _lead_inside(db, entry: Path, _artifact: str) -> None:  # noqa: F811
    """A document registered long before now has its path inside the entry."""
    path = str(entry / "sub" / "result.txt")
    changed = db.execute("UPDATE artifact_identities SET path=?, external_id=? WHERE id='i5'", (path, path)).rowcount
    db.commit()
    assert changed == 1


def _hand_over(db, entry: Path, artifact: str) -> None:  # noqa: F811
    rehome_artifact(
        integration="local", type="document", external_id=str(entry / "top.txt"), new_owner_thread_id=UI_PRINCIPAL,
        actor_thread_id=AGENT, authority="owner", reason="handed over", source_path="test", db=db)
    db.commit()


def _register_elsewhere(db, entry: Path, _artifact: str) -> None:  # noqa: F811
    register(db, entry.parent / "another" / "page.md", retention="durable")


@pytest.mark.parametrize(("change", "leaves"), [
    (_mark, False), (_lead_inside, False), (_hand_over, False), (_register_elsewhere, True)])
def test_reading_again_sees_the_change_and_works_out_only_paths_it_has_not_met(
        db, workspace, agent, at, monkeypatch, change, leaves):  # noqa: F811
    """With the entry already moved aside, so the reading must not take as long as the first."""
    seen: list[Path] = []
    real_key, real_resolve = path_spelling.containment_key, path_resolve._resolve_absolute
    monkeypatch.setattr(path_spelling, "containment_key", lambda path: (seen.append(path), real_key(path))[1])
    monkeypatch.setattr(path_resolve, "_resolve_absolute",
                        lambda path, memo: (path in memo or seen.append(path), real_resolve(path, memo))[1])
    _fill(db, workspace, 0, 1000)
    entry = make_folder(agent / "draft")
    artifact = register(db, entry / "top.txt")
    first: list[int] = []

    def act() -> None:
        change(db, entry, artifact)
        first.append(len(seen))
        seen.clear()

    ran = at("as the lock is taken", act)

    report = cleanup.run_cleanup(db, now=SOON)

    assert ran and (report.removed, report.put_back) == (([entry], []) if leaves else ([], [entry]))
    assert report.unread == report.refused == [] and entry.exists() is not leaves
    documents = {path for path in seen if Path(path).name.startswith("document-")}
    assert first[0] > 2000 and documents == set() and len(seen) < 100


def test_a_removal_costs_the_same_however_much_is_registered(db, workspace, agent, monkeypatch):  # noqa: F811
    """Under the write lock, always; outside it, for every entry after the one the registry was read for."""
    done = {"steps": 0, "names": 0}
    under_lock: list[tuple[int, int]] = []
    whole: list[tuple[int, int]] = []

    def step() -> int:
        done["steps"] += 1
        return 0

    def counted_key(path, _real=path_spelling.containment_key):
        done["names"] += 1
        return _real(path)

    @contextmanager
    def counted(into: list):
        before = dict(done)
        yield
        into.append((done["steps"] - before["steps"], done["names"] - before["names"]))

    real_lock, real_remove = remover.write_transaction, cleanup.remove_entry

    @contextmanager
    def lock(*args, **kwargs):
        with counted(under_lock), real_lock(*args, **kwargs) as connection:
            yield connection

    def remove(*args):
        with counted(whole):
            real_remove(*args)

    monkeypatch.setattr(path_spelling, "containment_key", counted_key)
    monkeypatch.setattr(remover, "write_transaction", lock)
    monkeypatch.setattr(cleanup, "remove_entry", remove)
    costs = {}
    # The run at 5 is not compared: SQLite counts compiling a statement too, once for each connection.
    for start, size in ((0, 5), (5, 10), (10, 1000)):
        _fill(db, workspace, start, size)
        for name in ("a", "b", "c"):
            register(db, make_file(agent / "working" / f"{name}-{size:04}.md"))
        db.execute("DELETE FROM file_removal_panes")
        db.execute("DELETE FROM file_removals")
        db.commit()
        under_lock.clear()
        whole.clear()
        db.set_progress_handler(step, 1)
        try:
            report = cleanup.run_cleanup(db, now=SOON)
        finally:
            db.set_progress_handler(None, 0)
        assert len(report.removed) == len(under_lock) == len(whole) == 3
        costs[size] = {"under the lock": list(under_lock), "each further entry": whole[1:], "first entry": whole[0]}

    for steps, names in costs[10]["under the lock"]:
        assert steps > 0 and names == 0  # SQL is counted; path checks happen outside the lock.
    assert costs[10]["first entry"][1] > 0
    assert costs[1000]["first entry"] > costs[10]["first entry"]  # And see the registry being read.
    assert costs[1000]["under the lock"] == costs[10]["under the lock"]
    assert costs[1000]["each further entry"] == costs[10]["each further entry"]
