"""A kept copy is found where it was kept, whatever happens to its document afterwards.

Approve goes through the clear route's own body, moves through the artifact registry's
hand-off and relocation, and later versions through the person's document save.
"""

import hashlib
import uuid
from pathlib import Path

import pytest

from api.attention_action_models import ClearBody
from api.attention_approval import clear_with_approval
from doceditor.document_save import DocumentSave, _write_document
from plans import service as plans_service
from plans.approval_copies import _copy
from plans.approved_versions import approved_versions_for_node
from plans.boundary import PlanActor, mutate
from plans.user_ask import raised_asks
from registry import ownership, service
from registry.relocate import relocate_artifact
from tests.registry_helpers import make_thread
from tests.test_shared_document_ownership import ownership_scope as ownership_scope

PICTURE = b"\x89PNG\r\n\x1a\nkept picture"


def _project_of(db, thread_id: str) -> str | None:
    return db.execute("SELECT project_id FROM threads WHERE id=?", (thread_id,)).fetchone()["project_id"]


def _beta_thread(scope) -> str:
    """A thread of a second project, with its own planning folder."""
    (scope["workspace"] / "projects" / "beta").mkdir(parents=True, exist_ok=True)
    scope["db"].execute(
        "INSERT OR IGNORE INTO projects (id,name,path,status,created_at,updated_at) VALUES (?,?,?,?,?,?)",
        ("project-beta", "Beta", "workspace://workspace-stable-id/projects/beta", "active", "t", "t"),
    )
    return make_thread(scope["db"], project_id="project-beta", title="Beta", prefix="beta")


def _document(scope, thread_id: str, name: str, raw: bytes) -> tuple[str, Path]:
    project = _project_of(scope["db"], thread_id)
    root = scope["workspace"] / "projects" / {"project-alpha": "alpha", "project-beta": "beta"}[str(project)]
    path = root / ".threads" / thread_id / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    service.register_write_strict(thread_id, str(path), db=scope["db"])
    scope["db"].commit()
    return service.find_file_identity(str(path), db=scope["db"])["id"], path


def _approve(scope, thread_id: str, artifact_id: str, path: Path, *, before_answer=lambda: None) -> str:
    """The agent asks, the person approves what the bar shows. Returns the task that asked."""
    db = scope["db"]
    plan = plans_service.ensure_plan("thread", thread_id, db=db)
    node = plans_service.add_node(plan.id, kind="task", title="Review", acceptance_criteria="Reviewed", db=db)
    db.commit()
    mutate(
        plan.id, "block_node", {
            "node_id": node.id, "reason_key": "review", "reason": "Read it",
            "owner_kind": "user", "owner_id": None, "ask_artifact_id": artifact_id,
            "expected_revision": plans_service._node_row(db, node.id)["revision"],
        }, actor=PlanActor(thread_id, "steve", _project_of(db, thread_id)), provenance="test.approval_copy_paths",
        mutation_id=uuid.uuid4().hex, db=db,
    )
    db.commit()
    before_answer()
    shown = path.read_bytes().decode("utf-8", errors="replace")
    clear_with_approval(artifact_id, ClearBody(
        token="unused-by-this-function", outcome="answer", verdict="approved",
        hold_ids=[str(ask["hold_id"]) for ask in raised_asks(db, artifact_id)],
        doc_sha256=hashlib.sha256(shown.encode("utf-8")).hexdigest(),
    ), [], True)
    return node.id


def _hand_to(scope, artifact_id: str, path: Path, old_owner: str, new_owner: str) -> None:
    row = scope["db"].execute(
        "SELECT integration,type,external_id FROM artifact_identities WHERE id=?", (artifact_id,),
    ).fetchone()
    ownership.rehome_artifact(
        integration=row["integration"], type=row["type"], external_id=row["external_id"],
        new_owner_thread_id=new_owner, actor_thread_id=old_owner, authority="owner",
        reason="moved", source_path=str(path), db=scope["db"],
    )
    scope["db"].commit()


def _copies(scope, node_id: str) -> list[dict]:
    return approved_versions_for_node(node_id, db=scope["db"])[0]["copies"]


def _bytes(copies: list[dict]) -> list[bytes]:
    return [Path(copy["copy_path"]).read_bytes() for copy in copies]


def _save(scope, thread_id: str, path: Path, text: str) -> None:
    _write_document(DocumentSave(str(path), text, project_id=_project_of(scope["db"], thread_id),
                                 thread_id=thread_id), path, direct_user=True)


def _kept(scope, project: str, raw: bytes, suffix: str = ".md") -> Path:
    name = hashlib.sha256(raw).hexdigest()[:16] + suffix
    return scope["workspace"].resolve() / "projects" / project / ".corsia" / "approved" / name


@pytest.mark.parametrize("destination", ["other project", "workspace"])
def test_copy_is_found_after_the_document_changes_scope(ownership_scope, destination):
    scope = ownership_scope
    owner = scope["owner"]
    artifact, path = _document(scope, owner, "moved.md", b"# Approved\n")
    node = _approve(scope, owner, artifact, path)
    kept = _copies(scope, node)[0]["copy_path"]
    new_owner = (_beta_thread(scope) if destination == "other project"
                 else make_thread(scope["db"], title="Workspace chat", prefix="ws"))

    _hand_to(scope, artifact, path, owner, new_owner)

    copies = _copies(scope, node)
    assert copies[0]["copy_path"] == kept == str(_kept(scope, "alpha", b"# Approved\n"))
    assert _bytes(copies) == [b"# Approved\n"]


def test_copy_is_found_after_a_rename_to_another_file_type(ownership_scope):
    scope = ownership_scope
    owner = scope["owner"]
    artifact, path = _document(scope, owner, "renamed.md", b"Approved\n")
    node = _approve(scope, owner, artifact, path)

    relocate_artifact(artifact, str(path.with_suffix(".txt")), actor_thread_id=owner, db=scope["db"])

    copies = _copies(scope, node)
    assert copies[0]["path"] == str(path.with_suffix(".txt").resolve())
    assert copies[0]["copy_path"].endswith(".md")
    assert _bytes(copies) == [b"Approved\n"]


def test_image_copy_is_found_after_the_document_moves(ownership_scope):
    scope = ownership_scope
    owner = scope["owner"]
    text = b"![shot](shot.png)\n"
    artifact, path = _document(scope, owner, "framed.md", text)
    (path.parent / "shot.png").write_bytes(PICTURE)
    node = _approve(scope, owner, artifact, path)

    _hand_to(scope, artifact, path, owner, _beta_thread(scope))

    copies = _copies(scope, node)
    assert [copy["role"] for copy in copies] == ["page", "frame"]
    assert _bytes(copies) == [text, PICTURE]


def test_replacing_one_of_two_same_copies_deletes_only_its_own(ownership_scope):
    scope = ownership_scope
    alpha, beta = scope["owner"], _beta_thread(scope)
    documents = []
    for thread, name in ((alpha, "one.md"), (beta, "two.md")):
        artifact, path = _document(scope, thread, name, b"asked\n")
        _approve(scope, thread, artifact, path)
        _save(scope, thread, path, "same words\n")
        documents.append(path)
    mine, theirs = _kept(scope, "alpha", b"same words\n"), _kept(scope, "beta", b"same words\n")
    assert mine.exists() and theirs.exists()

    _save(scope, alpha, documents[0], "changed\n")

    assert not mine.exists()
    assert theirs.read_bytes() == b"same words\n"


def test_replacing_a_version_after_a_move_leaves_no_copy_behind(ownership_scope):
    scope = ownership_scope
    alpha, beta = scope["owner"], _beta_thread(scope)
    artifact, path = _document(scope, alpha, "kept.md", b"asked\n")
    _approve(scope, alpha, artifact, path)
    _save(scope, alpha, path, "before the move\n")
    before = _kept(scope, "alpha", b"before the move\n")
    assert before.exists()
    _hand_to(scope, artifact, path, alpha, beta)

    # The person saves the file where it still lies; it now belongs to the second project's thread.
    _write_document(DocumentSave(str(path), "after the move\n", project_id="project-alpha"), path, direct_user=True)

    assert not before.exists()
    assert _kept(scope, "beta", b"after the move\n").read_bytes() == b"after the move\n"


@pytest.mark.parametrize("raw", [b"caf\xe9\n", "\ufeffwith a mark\r\nand CRLF\r\n".encode("utf-8")],
                         ids=["not utf-8", "byte order mark and CRLF"])
def test_the_copy_keeps_the_exact_bytes_of_the_page_the_bar_showed(ownership_scope, raw):
    scope = ownership_scope
    owner = scope["owner"]
    artifact, path = _document(scope, owner, "bytes.md", raw)

    node = _approve(scope, owner, artifact, path)

    copies = _copies(scope, node)
    assert _bytes(copies) == [raw]
    assert copies[0]["sha256"] == hashlib.sha256(raw).hexdigest()


def test_a_copy_that_fails_part_way_leaves_no_file_under_its_hash(tmp_path, monkeypatch):
    def full(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "chmod", full)
    with pytest.raises(OSError):
        _copy(tmp_path, b"# Approved\n", ".md", [], {})

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("lost", ["folder moved behind a link", "project gone"])
def test_an_approval_goes_through_as_not_kept_when_the_project_cannot_be_resolved(ownership_scope, lost):
    scope = ownership_scope
    thread = _beta_thread(scope)
    artifact, path = _document(scope, thread, "plan.md", b"Approved page\n\n![frame](frame.png)\n")
    path.with_name("frame.png").write_bytes(PICTURE)

    def lose_project() -> None:
        if lost == "project gone":
            scope["db"].execute("PRAGMA foreign_keys=OFF")
            scope["db"].execute("DELETE FROM projects WHERE id='project-beta'")
            scope["db"].commit()
            return
        folder = scope["workspace"] / "projects" / "beta"
        elsewhere = scope["workspace"] / "elsewhere"
        folder.rename(elsewhere)
        folder.symlink_to(elsewhere, target_is_directory=True)

    node = _approve(scope, thread, artifact, path, before_answer=lose_project)

    page, image = _copies(scope, node)
    assert page["not_kept"] and "copy_path" not in page
    assert image["not_kept"] and "copy_path" not in image


def test_a_picture_that_links_to_itself_is_not_kept_and_the_page_is(ownership_scope):
    scope = ownership_scope
    thread = _beta_thread(scope)
    artifact, path = _document(scope, thread, "plan.md", b"Approved page\n\n![loop](loop.png)\n")
    path.with_name("loop.png").symlink_to("loop.png")

    page, image = _copies(scope, _approve(scope, thread, artifact, path))

    assert Path(page["copy_path"]).read_bytes() == path.read_bytes()
    assert image["not_kept"] and "copy_path" not in image
