"""Three routes may not own an instruction or standards file that nobody chose an owner for.

A file in a scope's `context/` or `shared/standards/` is an instruction file agents load, so it needs
an owner the person or the scope's lead chose. Hand-over to the person, creation naming an owner, and the
conductor adopting an unowned file are each refused there, and unchanged for every other file.
Real registry and ownership code on a fresh workspace; expected texts are written out in full.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from infra.conductor import WORKSPACE_SCOPE, set_scope_coordinator
from infra.database import get_db
from infra.settings import set_setting
from registry import service as registry_service
from registry.document_ownership import gate_existing_document
from registry.shared_documents import _creation_owner
from registry.shared_write_errors import DocumentOwnershipRefused, DurableWritePolicyError
from tests.event_routing_helpers import mk_session
from tests.project_ref_helpers import project_ref, select_workspace, write_project_context

HAND = "Handing it to the person from an agent that may not own it"
CREATE = "Creating it with an owner you named"
ADOPT = "Taking over an unowned file by writing to it"


def _text(path: str, who: str, what: str) -> str:
    return (
        f"`{path}` is an instruction file agents load, so it needs an owner the person or {who} chose. "
        f"{what} was refused. Ask {who} to take it on, or put the file outside `context/` and `shared/standards/`."
    )


@pytest.fixture
def world(isolated_db, tmp_path, monkeypatch):
    root = (tmp_path / "workspace").resolve()
    (root / "context").mkdir(parents=True)
    select_workspace(monkeypatch, root)
    monkeypatch.setattr(registry_service, "get_allowed_dirs_rw", lambda **_kwargs: [root])
    db = get_db()
    try:
        db.execute(
            "INSERT INTO projects (id, name, path, created_at, updated_at) VALUES (?, ?, ?, 't', 't')",
            ("alpha", "Alpha", project_ref("alpha")))
        db.commit()
        write_project_context(root, "alpha")
        for thread_id, title, project in (("lead", "Lead agent", None), ("cond", "Alpha conductor", "alpha"),
                                          ("plain", "Plain chat", None), ("plain-p", "Plain chat", "alpha"),
                                          ("agent-a", "Agent A", None), ("ship-owner", "Ship owner", None)):
            mk_session(thread_id, project_id=project)
            db.execute("UPDATE threads SET title=?, agent_enabled=? WHERE id=?",
                       (title, 0 if thread_id.startswith("plain") else 1, thread_id))
        db.commit()
        assert set_scope_coordinator(WORKSPACE_SCOPE, "lead", db=db)
        assert set_scope_coordinator("alpha", "cond", db=db)
        db.commit()
    finally:
        db.close()
    return root


def _make(root: Path, relative: str, owner: str | None = None) -> tuple[Path, dict | None]:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# text\n")
    if owner is None:
        return path, None
    db = get_db()
    try:
        artifact = registry_service.register_write_strict(owner, str(path), db=db)
        db.commit()
        return path, artifact
    finally:
        db.close()


def _owner(path: Path) -> str | None:
    from registry.instruction_owners import recorded_owner

    db = get_db()
    try:
        return recorded_owner(path, db=db)
    finally:
        db.close()


# (relative path, shown path, who may own it, project id, lead thread)
REFUSED = [
    ("context/RULES.md", "context/RULES.md", "Lead agent", None, "lead"),
    ("projects/alpha/context/PROJECT.md", "context/PROJECT.md", "Alpha conductor", "alpha", "cond"),
    ("shared/standards/ship.md", "shared/standards/ship.md", "Lead agent", None, "lead"),
    ("projects/alpha/shared/standards/ship.md", "shared/standards/ship.md", "Alpha conductor", "alpha", "cond"),
]
ALLOWED = [
    ("shared/docs/note.md", None, "lead"),
    ("projects/alpha/shared/docs/note.md", "alpha", "cond"),
    (".threads/agent-a/context/RESPONSIBILITY.md", None, "agent-a"),
    ("projects/alpha/.threads/agent-a/context/RESPONSIBILITY.md", "alpha", "agent-a"),
]


# --- route 1: hand-over to the person ---------------------------------------------------------

async def _hand_over(artifact: dict, actor: str) -> str:
    from tools.artifact_ownership import ArtifactRehomeTool

    return await ArtifactRehomeTool().execute(
        integration=artifact["integration"], type=artifact["type"], external_id=artifact["external_id"],
        new_owner_thread_id="user", reason="here you go", _thread_id=actor)


@pytest.mark.asyncio
@pytest.mark.parametrize(("relative", "shown", "who", "_project", "_lead"), REFUSED)
async def test_an_agent_that_may_not_own_a_loading_file_cannot_hand_it_to_the_person(
        world, relative, shown, who, _project, _lead):
    path, artifact = _make(world, relative, "agent-a")
    out = await _hand_over(artifact, "agent-a")
    assert out == f"Error: {_text(shown, who, HAND)}"
    assert _owner(path) == "agent-a"


@pytest.mark.asyncio
@pytest.mark.parametrize(("relative", "_shown", "_who", "_project", "lead"), REFUSED)
async def test_the_lead_handing_over_a_file_it_owns_is_unchanged(world, relative, _shown, _who, _project, lead):
    path, artifact = _make(world, relative, lead)
    out = await _hand_over(artifact, lead)
    assert "new_owner_thread_id" in json.loads(out)
    assert _owner(path) == "ui"


@pytest.mark.asyncio
async def test_a_project_owned_instruction_file_still_gets_the_old_project_refusal(world):
    from registry import models
    from tools.artifact_person_handover import PROJECT_DOCUMENT_REFUSAL

    path, artifact = _make(world, "projects/alpha/context/PROJECT.md", models.project_sentinel("alpha"))
    assert await _hand_over(artifact, "cond") == f"Error: {PROJECT_DOCUMENT_REFUSAL}"
    assert _owner(path) == models.project_sentinel("alpha")


def _ship_owned_by(monkeypatch, owner):
    monkeypatch.setattr("registry.instruction_owners.workflow_owner",
                        lambda file, db: owner if file.workflow_ref == "ship" else None)


@pytest.mark.asyncio
async def test_a_workflow_owner_may_hand_over_its_standards_file(world, monkeypatch):
    _ship_owned_by(monkeypatch, "ship-owner")
    path, artifact = _make(world, "shared/standards/ship.md", "ship-owner")
    assert "new_owner_thread_id" in json.loads(await _hand_over(artifact, "ship-owner"))
    assert _owner(path) == "ui"


@pytest.mark.asyncio
async def test_another_agent_holding_a_standards_file_is_refused_naming_the_workflow_owner(world, monkeypatch):
    _ship_owned_by(monkeypatch, "ship-owner")
    path, artifact = _make(world, "shared/standards/ship.md", "agent-a")
    out = await _hand_over(artifact, "agent-a")
    assert out == f"Error: {_text('shared/standards/ship.md', 'Ship owner', HAND)}"
    assert _owner(path) == "agent-a"


@pytest.mark.asyncio
@pytest.mark.parametrize(("relative", "_project", "owner"), ALLOWED)
async def test_handing_any_other_file_to_the_person_still_works(world, relative, _project, owner):
    path, artifact = _make(world, relative, owner)
    out = await _hand_over(artifact, owner)
    assert "new_owner_thread_id" in json.loads(out)
    assert _owner(path) == "ui"


# --- route 2: an owner named at creation ------------------------------------------------------

def _create(path: Path, *, thread: str, project: str | None, direct_user: bool = False, owner: str | None = None):
    db = get_db()
    try:
        return _creation_owner(
            path=path, thread_id=thread, project_id=project, direct_user=direct_user, requested_owner=owner, db=db)
    finally:
        db.close()


@pytest.mark.parametrize(("relative", "shown", "who", "project", "_lead"), REFUSED)
@pytest.mark.parametrize("named", ["user", "conductor"])
def test_naming_the_person_or_conductor_for_a_loading_file_is_refused(world, relative, shown, who, project, _lead, named):
    plain = "plain-p" if project else "plain"
    with pytest.raises(DurableWritePolicyError) as refused:
        _create(world / relative, thread=plain, project=project, owner=named)
    assert str(refused.value) == _text(shown, who, CREATE)


@pytest.mark.parametrize(("relative", "shown", "who", "project", "lead"), REFUSED)
def test_a_persistent_agent_or_the_person_creating_a_loading_file_is_unchanged(world, relative, shown, who, project, lead):
    plain = "plain-p" if project else "plain"
    assert _create(world / relative, thread=lead, project=project) == lead
    assert _create(world / relative, thread=lead, project=project, owner="user") == lead
    assert _create(world / relative, thread=plain, project=project, direct_user=True) == "ui"


@pytest.mark.parametrize(("relative", "project", "_owner_thread"), ALLOWED)
@pytest.mark.parametrize("named", ["user", "conductor"])
def test_naming_an_owner_for_any_other_file_still_works(world, relative, project, _owner_thread, named):
    plain = "plain-p" if project else "plain"
    expected = "ui" if named == "user" else ("cond" if project else "lead")
    assert _create(world / relative, thread=plain, project=project, owner=named) == expected


# --- route 3: the conductor adopting an unowned file ------------------------------------------

def _gate(path: Path, *, thread: str, scope_root: Path, project: str | None, direct_user: bool = False):
    db = get_db()
    try:
        scope_id = project or WORKSPACE_SCOPE
        set_setting(f"shared_ownership:{scope_id}", {"shared_ownership_enforced_at": "2026-01-01"}, db=db)
        conductor = "cond" if project else "lead"
        artifact = registry_service.find_file_identity(str(path), db=db)
        result = gate_existing_document(
            path, b"new text\n", scope_root=scope_root, scope_id=scope_id, conductor_id=conductor,
            thread_id=thread, direct_user=direct_user, artifact=artifact, db=db)
        return result
    finally:
        db.commit()
        db.close()


def _root(world: Path, project: str | None) -> Path:
    return world / "projects" / "alpha" if project else world


@pytest.mark.parametrize(("relative", "shown", "who", "project", "lead"), REFUSED)
def test_an_other_writer_does_not_adopt_an_unowned_loading_file(world, relative, shown, who, project, lead):
    path, _ = _make(world, relative)
    with pytest.raises(DurableWritePolicyError) as refused:
        _gate(path, thread="agent-a", scope_root=_root(world, project), project=project)
    assert str(refused.value) == _text(shown, who, ADOPT)
    assert _owner(path) is None


@pytest.mark.parametrize(("relative", "_shown", "_who", "project", "lead"), REFUSED)
def test_the_lead_or_the_person_writing_adopts_it(world, relative, _shown, _who, project, lead):
    path, _ = _make(world, relative)
    actor, owner, *_ = _gate(path, thread=lead, scope_root=_root(world, project), project=project)
    assert _owner(path) == lead
    other, _ = _make(world, relative.replace("RULES", "OTHER").replace("PROJECT", "OTHER").replace("ship", "other"))
    _gate(other, thread="plain-p" if project else "plain", scope_root=_root(world, project), project=project,
          direct_user=True)
    assert _owner(other) == lead


@pytest.mark.parametrize(("relative", "project", "_owner_thread"), ALLOWED)
def test_any_other_writer_still_adopts_any_other_unowned_file(world, relative, project, _owner_thread):
    path, _ = _make(world, relative)
    # Adopted to the conductor as before; the ordinary non-owner refusal that follows is not ours.
    with pytest.raises(DocumentOwnershipRefused):
        _gate(path, thread="agent-a", scope_root=_root(world, project), project=project)
    assert _owner(path) == ("cond" if project else "lead")
