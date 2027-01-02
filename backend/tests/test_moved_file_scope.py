"""A new file with the bytes of another project's document gets a record of its own."""

from __future__ import annotations

import json
import shutil
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.registry_helpers import make_thread
from tests.test_shared_document_ownership import _write, ownership_scope  # noqa: F401

SAME = "same bytes\n"


@pytest.fixture
def two_projects(ownership_scope):  # noqa: F811
    """Alpha's ``plan.md`` with an owner and a comment, and a second project with its own agent."""
    scope, db = ownership_scope, ownership_scope["db"]
    first = _write(scope, "plan.md", SAME)["artifact"]["id"]
    beta = _shared(scope["workspace"] / "projects" / "beta")
    db.execute(
        "INSERT INTO projects (id,name,path,status,created_at,updated_at) VALUES (?,?,?,?,?,?)",
        ("project-beta", "Beta", "workspace://workspace-stable-id/projects/beta", "active", "t", "t"),
    )
    agent = make_thread(db, project_id="project-beta", title="Beta docs", prefix="beta")
    db.execute("UPDATE threads SET agent_enabled=1 WHERE id=?", (agent,))
    _comment(db, first)
    return {**scope, "first": first, "beta": beta, "agent": agent, "plan": scope["category"] / "plan.md"}


def _shared(root):
    category = root / "shared" / "documents"
    category.mkdir(parents=True)
    (root / "shared" / "INDEX.md").write_text("# Shared\n", encoding="utf-8")
    (category / "INDEX.md").write_text("# Documents\n", encoding="utf-8")
    return category


def _comment(db, artifact_id: str) -> None:
    db.execute(
        "INSERT INTO doc_comments (id,artifact_id,author,body,created_at,updated_at) VALUES (?,?,?,?,?,?)",
        ("plan-comment", artifact_id, "Reviewer", "Keep this", "t", "t"),
    )
    db.commit()


def _create(scope, target, *, thread_id: str, project_id: str | None) -> str:
    from registry.durable_writes import write_text

    return write_text(
        target, SAME, thread_id=thread_id, project_id=project_id, workspace=scope["workspace"],
        description="A file with the same bytes", update_trigger="when source facts change",
    )["artifact"]["id"]


def _record(db, artifact_id: str) -> tuple:
    from registry.shared_principals import artifact_owner

    path = db.execute("SELECT path FROM artifact_identities WHERE id=?", (artifact_id,)).fetchone()["path"]
    commented = db.execute("SELECT artifact_id FROM doc_comments WHERE id='plan-comment'").fetchone()["artifact_id"]
    return path, artifact_owner(artifact_id, db=db), commented


def _folder_moved(scope) -> None:
    scope["root"].rename(scope["workspace"].parent / "alpha-elsewhere")


def _only_the_file_gone(scope) -> None:
    scope["plan"].unlink()


def _folder_replaced(scope, place) -> None:
    _folder_moved(scope)
    scope["root"].symlink_to(place, target_is_directory=True)


GONE = {
    "folder moved": _folder_moved,
    "only the file gone": _only_the_file_gone,
    "folder replaced, nothing there": lambda scope: _folder_replaced(scope, scope["workspace"] / "archive" / "alpha"),
    "folder replaced by the other project's": lambda scope: _folder_replaced(scope, scope["workspace"] / "projects" / "beta"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("gone", GONE)
async def test_another_projects_document_keeps_its_record(two_projects, gone):
    from tools.documents import DocCommentsListTool

    scope, db = two_projects, two_projects["db"]
    before = _record(db, scope["first"])
    GONE[gone](scope)

    copy = _create(scope, scope["beta"] / "copy.md", thread_id=scope["agent"], project_id="project-beta")

    assert copy != scope["first"]
    assert _record(db, scope["first"]) == before == (str(scope["plan"]), scope["owner"], scope["first"])
    listed = json.loads(await DocCommentsListTool().execute(artifact_id=copy, _thread_id=scope["agent"], status="all"))
    assert (listed["artifact_id"], listed["comments"]) == (copy, [])


def test_a_removed_projects_document_is_not_the_workspaces(two_projects):
    scope, db = two_projects, two_projects["db"]
    category = _shared(scope["workspace"])
    agent = make_thread(db, project_id=None, title="Workspace docs", prefix="workspace")
    db.execute("UPDATE threads SET agent_enabled=1 WHERE id=?", (agent,))
    db.execute("UPDATE threads SET project_id=NULL WHERE project_id='project-alpha'")
    db.execute("DELETE FROM projects WHERE id='project-alpha'")
    db.commit()
    before = _record(db, scope["first"])
    shutil.rmtree(scope["root"])

    copy = _create(scope, category / "copy.md", thread_id=agent, project_id=None)

    assert copy != scope["first"]
    assert _record(db, scope["first"]) == before


def test_a_move_is_recovered_when_another_project_has_lost_the_same_bytes(two_projects):
    """The other project's match doesn't make this project's own move ambiguous."""
    from registry.moved_files import recover_moved_file_identity

    scope, db = two_projects, two_projects["db"]
    _create(scope, scope["beta"] / "copy.md", thread_id=scope["agent"], project_id="project-beta")
    (scope["beta"] / "copy.md").unlink()
    moved = scope["category"] / "plan-renamed.md"
    scope["plan"].rename(moved)

    assert recover_moved_file_identity(moved, actor_thread_id=scope["owner"], db=db)["id"] == scope["first"]
    assert _record(db, scope["first"]) == (str(moved), scope["owner"], scope["first"])


def test_a_workspace_document_moved_inside_the_workspace_is_recovered(two_projects):
    from registry.moved_files import recover_moved_file_identity

    scope, db = two_projects, two_projects["db"]
    category = _shared(scope["workspace"])
    agent = make_thread(db, project_id=None, title="Workspace docs", prefix="workspace")
    db.execute("UPDATE threads SET agent_enabled=1 WHERE id=?", (agent,))
    db.commit()
    first = _create(scope, category / "note.md", thread_id=agent, project_id=None)
    moved = category / "note-renamed.md"
    (category / "note.md").rename(moved)

    assert recover_moved_file_identity(moved, actor_thread_id=agent, db=db)["id"] == first


@pytest.fixture
def point_at(two_projects, monkeypatch):
    """Change a project's folder the way a person or agent does, through the project route."""
    import asyncio

    from api import projects
    from api.project_types import ProjectUpdate

    async def signed_in(_token):
        return {"id": "person"}

    monkeypatch.setattr(projects, "authenticate_async", signed_in)

    def change(project_id: str, folder) -> None:
        asyncio.run(projects.update_project("t", project_id, ProjectUpdate(path=str(folder))))

    return change


def test_a_project_whose_folder_was_renamed_keeps_its_documents(two_projects, point_at):
    scope, db = two_projects, two_projects["db"]
    renamed = scope["root"].with_name("alpha-renamed")
    scope["root"].rename(renamed)
    point_at("project-alpha", renamed)
    here = renamed / "shared" / "documents" / "plan.md"

    assert _create(scope, here, thread_id=scope["owner"], project_id="project-alpha") == scope["first"]
    assert _record(db, scope["first"]) == (str(here), scope["owner"], scope["first"])


def test_a_former_folder_given_to_another_project_does_not_give_it_the_documents(two_projects, point_at):
    scope, db = two_projects, two_projects["db"]
    before = _record(db, scope["first"])
    renamed = scope["root"].with_name("alpha-renamed")
    scope["root"].rename(renamed)
    point_at("project-alpha", renamed)
    (renamed / "shared" / "documents" / "plan.md").unlink()
    category = _shared(scope["root"])
    point_at("project-beta", scope["root"])

    copy = _create(scope, category / "copy.md", thread_id=scope["agent"], project_id="project-beta")

    assert copy != scope["first"]
    assert _record(db, scope["first"]) == before

    # The other project leaves that folder too: what the first one left there is still the first one's.
    last = scope["workspace"] / "projects" / "beta-last"
    scope["root"].rename(last)
    point_at("project-beta", last)
    back = renamed / "shared" / "documents" / "plan-again.md"

    assert _create(scope, back, thread_id=scope["owner"], project_id="project-alpha") == scope["first"]


def test_a_document_recovered_after_a_folder_change_belongs_to_where_it_is_now(two_projects, point_at):
    """Once CORSIA moves it to the other project, a later move by hand there is that project's own."""
    from registry.moved_files import recover_moved_file_identity
    from registry.relocate import relocate_artifact

    scope, db = two_projects, two_projects["db"]
    renamed = scope["root"].with_name("alpha-renamed")
    scope["root"].rename(renamed)
    point_at("project-alpha", renamed)
    here = renamed / "shared" / "documents" / "plan.md"
    recover_moved_file_identity(here, actor_thread_id=scope["owner"], db=db)
    there = scope["beta"] / "plan.md"
    relocate_artifact(scope["first"], str(there), actor_thread_id=scope["owner"], db=db)
    moved = scope["beta"] / "plan-renamed.md"
    there.rename(moved)

    assert recover_moved_file_identity(moved, actor_thread_id=scope["agent"], db=db)["id"] == scope["first"]


def test_a_former_folder_that_became_a_link_still_says_whose_its_documents_are(two_projects, point_at):
    """What stands at the old place when the project leaves it doesn't decide whether its records are noted."""
    scope, db = two_projects, two_projects["db"]
    before = _record(db, scope["first"])
    renamed = scope["root"].with_name("alpha-renamed")
    scope["root"].rename(renamed)
    scope["root"].symlink_to(renamed, target_is_directory=True)
    point_at("project-alpha", renamed)
    (renamed / "shared" / "documents" / "plan.md").unlink()
    scope["root"].unlink()
    category = _shared(scope["root"])
    point_at("project-beta", scope["root"])

    copy = _create(scope, category / "copy.md", thread_id=scope["agent"], project_id="project-beta")

    assert copy != scope["first"]
    assert _record(db, scope["first"]) == before


@pytest.mark.parametrize("leaves", ["the record's folder", "the folder the file came to"])
def test_a_folder_change_between_planning_and_writing_stops_the_recovery(two_projects, point_at, leaves):
    from registry.moved_files import apply_moved_file_recovery, plan_moved_file_recovery

    scope, db = two_projects, two_projects["db"]
    if leaves == "the folder the file came to":  # the record is noted already, so only the project's own row changes
        renamed = scope["root"].with_name("alpha-renamed")
        scope["root"].rename(renamed)
        point_at("project-alpha", renamed)
        moved = renamed / "shared" / "documents" / "plan-renamed.md"
        (renamed / "shared" / "documents" / "plan.md").rename(moved)
    else:
        moved = scope["category"] / "plan-renamed.md"
        scope["plan"].rename(moved)
    before = _record(db, scope["first"])
    plan = plan_moved_file_recovery(moved, actor_thread_id=scope["owner"], db=db)
    assert plan is not None and plan.identity["id"] == scope["first"]
    elsewhere = scope["workspace"] / "projects" / "alpha-elsewhere"
    elsewhere.mkdir()

    point_at("project-alpha", elsewhere)

    assert apply_moved_file_recovery(plan, actor_thread_id=scope["owner"], db=db) is None
    assert _record(db, scope["first"]) == before


@pytest.fixture
def no_disk_in_the_write(monkeypatch):
    """Fail any path lookup made while ``module``'s write transaction is open; returns the writes seen."""
    writing, writes = [], []

    def guard(module):
        opened = module.write_transaction

        @contextmanager
        def watched(*args, **kwargs):
            with opened(*args, **kwargs) as connection:
                writing.append(True)
                writes.append(kwargs["scope"])
                try:
                    yield connection
                finally:
                    writing.pop()

        def outside(original, name):
            def call(*args, **kwargs):
                assert not writing, f"filesystem {name} under SQLite writer"
                return original(*args, **kwargs)
            return call

        monkeypatch.setattr(module, "write_transaction", watched)
        for name in ("resolve", "exists", "is_file", "is_dir", "is_symlink"):
            monkeypatch.setattr(Path, name, outside(getattr(Path, name), name))
        return writes

    return guard


def test_a_recovery_reads_no_disk_in_its_write(two_projects, no_disk_in_the_write):
    from registry import moved_files

    scope, db = two_projects, two_projects["db"]
    moved = scope["category"] / "plan-renamed.md"
    scope["plan"].rename(moved)
    writes = no_disk_in_the_write(moved_files)

    assert moved_files.recover_moved_file_identity(moved, actor_thread_id=scope["owner"], db=db)["id"] == scope["first"]
    assert writes == ["recover_moved_file_identity"]


def test_a_folder_change_reads_no_disk_in_its_write(two_projects, point_at, no_disk_in_the_write):
    from api import projects

    renamed = two_projects["root"].with_name("alpha-renamed")
    two_projects["root"].rename(renamed)
    writes = no_disk_in_the_write(projects)

    point_at("project-alpha", renamed)

    assert writes == ["project_update"]
