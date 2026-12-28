"""One project whose folder can't be resolved leaves the start-up passes working for every other one.

Real registry, database and folders. ``alpha`` is created first, so a pass that stops at it never
reaches ``beta``.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from infra.conductor import WORKSPACE_SCOPE, set_scope_coordinator
from infra.database import get_db
from infra.settings import get_setting
from registry import service
from tests.event_routing_helpers import mk_thread
from tests.project_ref_helpers import project_ref, select_workspace, write_project_context

_HANDED_OVER = "priorities_person_ownership_v1"


@pytest.fixture
def scope(isolated_db, tmp_path, monkeypatch):
    """A workspace with projects ``alpha`` and ``beta``, each with a conductor, and an open connection."""
    root = (tmp_path / "workspace").resolve()
    (root / "context").mkdir(parents=True)
    select_workspace(monkeypatch, root)
    monkeypatch.setattr(service, "get_allowed_dirs_rw", lambda **_kwargs: [root])
    db = get_db()
    lead = mk_thread("lead-agent")
    assert set_scope_coordinator(WORKSPACE_SCOPE, lead, db=db)
    for slug in ("alpha", "beta"):
        db.execute(
            "INSERT INTO projects (id, name, path, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (slug, slug, project_ref(slug), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        write_project_context(root, slug)
        mk_thread(f"{slug}-lead", project_id=slug)
        assert set_scope_coordinator(slug, f"{slug}-lead", db=db)
    db.commit()
    yield root, db
    db.close()


def _replace_with_link(root: Path) -> None:
    """Move ``alpha``'s folder out of the workspace and leave a link in its place."""
    folder = root / "projects" / "alpha"
    folder.rename(root.parent / "alpha-moved")
    folder.symlink_to(root.parent / "alpha-moved", target_is_directory=True)


def _put_back(root: Path) -> None:
    folder = root / "projects" / "alpha"
    folder.unlink()
    (root.parent / "alpha-moved").rename(folder)


def _priorities(root: Path, slug: str) -> Path:
    path = root / "projects" / slug / "context" / "PRIORITIES.md"
    path.write_text("content\n", encoding="utf-8")
    return path


def _give(path: Path, owner: str, *, db) -> None:
    from registry.ownership import rehome_artifact

    artifact = service.find_file_identity(str(path), db=db) or service.register_write_strict(owner, str(path), db=db)
    rehome_artifact(
        integration=artifact["integration"], type=artifact["type"], external_id=artifact["external_id"],
        new_owner_thread_id=owner, actor_thread_id=None, authority="test", reason="test", source_path="test", db=db,
    )


def test_the_other_projects_files_get_their_owners_and_the_skipped_ones_do_once_it_is_back(scope):
    from registry.instruction_owners import assign_missing_owners, recorded_owner

    root, db = scope
    (root / "context" / "TEAM.md").write_text("content\n", encoding="utf-8")
    _replace_with_link(root)

    assert assign_missing_owners(root, db=db) == (3, 0)
    assert recorded_owner(root / "context" / "TEAM.md", db=db) == "lead-agent"
    assert recorded_owner(root / "projects/beta/context/PROJECT.md", db=db) == "beta-lead"

    _put_back(root)
    assert assign_missing_owners(root, db=db) == (2, 0)
    assert recorded_owner(root / "projects/alpha/context/PROJECT.md", db=db) == "alpha-lead"


def test_a_new_priorities_file_is_registered_while_another_projects_folder_is_gone(scope):
    from registry.instruction_owners import recorded_owner
    from registry.priorities_ownership import migrate_priorities_ownership

    root, db = scope
    alpha, beta = _priorities(root, "alpha"), _priorities(root, "beta")
    _replace_with_link(root)

    assert migrate_priorities_ownership(root, db=db) == 1
    assert recorded_owner(beta, db=db) == "ui"

    _put_back(root)
    assert migrate_priorities_ownership(root, db=db) == 1
    assert recorded_owner(alpha, db=db) == "ui"


def test_registered_priorities_files_are_handed_over_once_after_every_folder_resolves(scope):
    from registry.instruction_owners import recorded_owner
    from registry.priorities_ownership import migrate_priorities_ownership

    root, db = scope
    alpha, beta = _priorities(root, "alpha"), _priorities(root, "beta")
    _give(alpha, "alpha-lead", db=db)
    _give(beta, "beta-lead", db=db)
    _replace_with_link(root)

    assert migrate_priorities_ownership(root, db=db) == 0
    assert not get_setting(_HANDED_OVER, db=db)
    assert recorded_owner(beta, db=db) == "beta-lead"

    _put_back(root)
    assert migrate_priorities_ownership(root, db=db) == 2
    assert [recorded_owner(path, db=db) for path in (alpha, beta)] == ["ui", "ui"]

    # Handed over once: what the person gives to an agent afterwards stays there, broken folder or not.
    _give(beta, "beta-lead", db=db)
    _replace_with_link(root)
    assert migrate_priorities_ownership(root, db=db) == 0
    _put_back(root)
    assert migrate_priorities_ownership(root, db=db) == 0
    assert recorded_owner(beta, db=db) == "beta-lead"


def test_the_once_only_owner_corrections_wait_for_every_folder(scope):
    from loguru import logger
    from registry.instruction_owner_corrections import _MARKER, run_startup_backfill

    root, db = scope
    _replace_with_link(root)
    with pytest.raises(ValueError, match="alpha"):
        run_startup_backfill(root, logger)
    assert not get_setting(_MARKER, db=db)

    _put_back(root)
    run_startup_backfill(root, logger)
    assert get_setting(_MARKER, db=db)


def _interrupted_write(root: Path, slug: str | None, name: str, *, db, created_parent: bool = False) -> Path:
    """An interrupted save of ``shared/planning/<name>``, its bytes already in place. No ``slug`` means the workspace's own."""
    category = (root / "projects" / slug if slug else root) / "shared" / "planning"
    category.mkdir(parents=True, exist_ok=True)
    target = category / name
    target.write_text("# Planning\n", encoding="utf-8")
    intent = f"intent-{slug or 'workspace'}"
    scope_ref = project_ref(slug) if slug else project_ref("").removesuffix("/projects/")
    db.execute(
        "INSERT INTO durable_write_intents (id,operation,phase,actor_thread_id,artifact_type,external_id,target_path,"
        "stage_path,backup_path,source_path,description,content_sha256,created_parent,created_at,updated_at) "
        "VALUES (?,'write','file_applied',?,'document',?,?,?,NULL,NULL,'Planning',?,?,'t','t')",
        (
            intent, f"{slug or 'alpha'}-lead", f"{scope_ref}/shared/planning/{name}", str(target),
            str(category / f".corsia-write-{intent}.stage"), hashlib.sha256(target.read_bytes()).hexdigest(),
            int(created_parent),
        ),
    )
    db.commit()
    return target


@pytest.mark.parametrize("name, created_parent", [("plan.md", False), ("INDEX.md", True)])
def test_another_projects_interrupted_save_is_finished_under_that_project(scope, name, created_parent):
    from registry.durable_write_recovery import recovery_shared_target
    from registry.durable_writes import recover_write_intents

    root, db = scope
    target = _interrupted_write(root, "beta", name, db=db, created_parent=created_parent)
    _replace_with_link(root)
    row = dict(db.execute("SELECT * FROM durable_write_intents").fetchone())
    assert recovery_shared_target(target, row, workspace=root, db=db).scope_id == "beta"

    recover_write_intents(workspace=root)

    assert db.execute("SELECT COUNT(*) FROM durable_write_intents").fetchone()[0] == 0
    assert service.find_file_identity(str(target), db=db) is not None


def test_the_workspaces_own_interrupted_save_is_finished_under_the_workspace(scope):
    from registry.durable_write_recovery import recovery_shared_target
    from registry.durable_writes import recover_write_intents

    root, db = scope
    target = _interrupted_write(root, None, "plan.md", db=db)
    _replace_with_link(root)
    row = dict(db.execute("SELECT * FROM durable_write_intents").fetchone())
    assert recovery_shared_target(target, row, workspace=root, db=db).scope_id == "workspace"

    recover_write_intents(workspace=root)

    assert db.execute("SELECT COUNT(*) FROM durable_write_intents").fetchone()[0] == 0
    assert service.find_file_identity(str(target), db=db) is not None


def test_a_save_that_may_be_the_unresolved_projects_is_held_until_its_folder_resolves(scope):
    from registry.durable_writes import recover_write_intents

    root, db = scope
    target = _interrupted_write(root, "alpha", "plan.md", db=db)
    db.execute("UPDATE projects SET path=? WHERE id='alpha'", (project_ref("alpha").replace("/projects/", "/elsewhere/"),))
    db.commit()

    recover_write_intents(workspace=root)
    assert db.execute("SELECT id FROM durable_write_intents").fetchone()["id"] == "intent-alpha"
    assert service.find_file_identity(str(target), db=db) is None

    db.execute("UPDATE projects SET path=? WHERE id='alpha'", (project_ref("alpha"),))
    db.commit()
    recover_write_intents(workspace=root)
    assert db.execute("SELECT COUNT(*) FROM durable_write_intents").fetchone()[0] == 0
    assert service.find_file_identity(str(target), db=db) is not None
