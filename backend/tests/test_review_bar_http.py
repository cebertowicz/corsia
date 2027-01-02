"""The review bar over HTTP: its read, and the clear route's verdict, note and typed refusals."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

import pytest

from auth_fixtures import OWNER_TOKEN, OWNER_USER

from doc_feedback_helpers import add_comment


def _asked_document(thread_id: str, integration: str = "local") -> str:
    from infra.database import get_db
    from plans import service
    from plans.boundary import PlanActor, mutate

    db = get_db()
    try:
        db.execute(
            "INSERT OR IGNORE INTO threads (id,user_id,title,model,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (thread_id, OWNER_USER, "Style", "openai/test-checkpoint", "t", "t"),
        )
        db.commit()
        from infra import config
        from registry import models

        path = Path(config.WORKSPACE) / f"{thread_id}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("A proposal for review.")
        artifact = models.register_artifact(
            integration=integration, type="document", external_id=str(path), path=str(path),
            parent_thread_id=thread_id, title=path.name, db=db,
        )["id"]
        plan = service.ensure_plan("thread", thread_id, db=db)
        node = service.add_node(
            plan.id, kind="task", title="Review the proposal",
            acceptance_criteria="Reviewed", db=db,
        )
        db.commit()
        mutate(
            plan.id, "block_node", {
                "node_id": node.id, "reason_key": "review", "reason": "Read the proposal",
                "owner_kind": "user", "owner_id": None, "ask_artifact_id": artifact,
                "expected_revision": service._node_row(db, node.id)["revision"],
            }, actor=PlanActor(thread_id, OWNER_USER, None), provenance="test.review_bar",
            mutation_id=uuid.uuid4().hex, db=db,
        )
        db.commit()
        return artifact
    finally:
        db.close()


def _comment(artifact: str) -> None:
    from infra.database import get_db

    db = get_db()
    try:
        add_comment(db, artifact, author_kind="user", author="Steve", author_id=None)
    finally:
        db.close()


def _clear(client, artifact: str, **body):
    from infra.database import get_db

    db = get_db()
    try:
        row = db.execute("SELECT path FROM artifact_identities WHERE id=?", (artifact,)).fetchone()
        sha = hashlib.sha256(Path(row["path"]).read_bytes()).hexdigest()
    finally:
        db.close()
    payload = {"token": OWNER_TOKEN, "doc_sha256": sha, **{"outcome": "answer", **body}}
    if "hold_ids" not in payload:
        payload["hold_ids"] = _review(client, artifact)["hold_ids"]
    return client.post(f"/api/attention/{artifact}/clear", json=payload)


def _review(client, artifact: str) -> dict:
    response = client.get(
        f"/api/attention/{artifact}/review", headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
    )
    assert response.status_code == 200
    return response.json()


def test_the_read_carries_the_ask_and_the_round_count(integration_client):
    artifact = _asked_document(f"rb-read-{uuid.uuid4().hex[:6]}")

    before = _review(integration_client, artifact)
    _comment(artifact)
    after = _review(integration_client, artifact)

    assert before["ask_raised"] is True and before["ask_reason"] == "Read the proposal"
    assert len(before["hold_ids"]) == 1
    assert before["asker"]["name"] == "Style"
    assert before["round_feedback_count"] == 0
    assert after["round_feedback_count"] == 1


def test_request_changes_without_feedback_or_note_is_refused_with_a_code(integration_client):
    artifact = _asked_document(f"rb-note-{uuid.uuid4().hex[:6]}")

    refused = _clear(integration_client, artifact, verdict="changes_requested")

    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "note_required"
    sent = _clear(
        integration_client, artifact, verdict="changes_requested", note="Cut section 3.",
    )
    assert sent.status_code == 200
    assert sent.json()["review"] == {
        "verdict": "changes_requested", "note": "Cut section 3.",
        "feedback_counts": {"comments": 0, "suggestions": 0, "edits": 0},
        "feedback_ids": {"comments": [], "suggestions": [], "edits": []},
    }


def test_approval_keeps_page_and_records_missing_image(integration_client):
    from infra.database import get_db
    from plans.approved_versions import approved_versions_for_node

    artifact = _asked_document(f"rb-copy-{uuid.uuid4().hex[:6]}")
    db = get_db()
    try:
        path = Path(db.execute("SELECT path FROM artifact_identities WHERE id=?", (artifact,)).fetchone()["path"])
        path.write_text("Approved page\n\n![missing](missing-frame.png)\n")
        original = path.read_bytes()
        assert _clear(integration_client, artifact, verdict="approved").status_code == 200
        row = db.execute("SELECT node_id,doc_sha256,images FROM artifact_approvals WHERE artifact_id=?", (artifact,)).fetchone()
        assert row["doc_sha256"] == hashlib.sha256(original).hexdigest()
        copies = approved_versions_for_node(row["node_id"], db=db)[0]["copies"]
        assert Path(copies[0]["copy_path"]).read_bytes() == original
        assert copies[0]["sha256"] == row["doc_sha256"]
        assert copies[1]["not_kept"]
    finally:
        db.close()


def test_an_approval_of_text_the_server_no_longer_holds_is_stale_and_records_nothing(integration_client):
    from infra.database import get_db

    artifact = _asked_document(f"rb-moved-{uuid.uuid4().hex[:6]}")
    hold_ids = _review(integration_client, artifact)["hold_ids"]
    shown = hashlib.sha256(b"the text the bar showed\n").hexdigest()

    refused = _clear(integration_client, artifact, verdict="approved", doc_sha256=shown)

    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "ask_stale"
    assert refused.json()["detail"]["cause"] == "document_changed"
    assert _review(integration_client, artifact)["hold_ids"] == hold_ids
    db = get_db()
    try:
        assert db.execute("SELECT COUNT(*) FROM artifact_approvals WHERE artifact_id=?", (artifact,)).fetchone()[0] == 0
    finally:
        db.close()


def _document_of(artifact: str) -> Path:
    from infra.database import get_db

    db = get_db()
    try:
        return Path(db.execute("SELECT path FROM artifact_identities WHERE id=?", (artifact,)).fetchone()["path"])
    finally:
        db.close()


def _latest_page(artifact: str) -> dict:
    """The page entry of the latest version, through the read a later check of the work uses."""
    from infra.database import get_db
    from plans.approved_versions import approved_versions_for_node

    db = get_db()
    try:
        node = db.execute(
            "SELECT node_id FROM artifact_approvals WHERE artifact_id=? AND node_id IS NOT NULL LIMIT 1", (artifact,),
        ).fetchone()["node_id"]
        return approved_versions_for_node(node, db=db)[0]["copies"][0]
    finally:
        db.close()


def _ask_again(artifact: str) -> None:
    """A second task of the document's owner asks for the same review."""
    from infra.database import get_db
    from plans import service
    from plans.boundary import PlanActor, mutate

    thread = _document_of(artifact).stem
    db = get_db()
    try:
        plan = service.ensure_plan("thread", thread, db=db)
        node = service.add_node(plan.id, kind="task", title="Review again", acceptance_criteria="Reviewed", db=db)
        db.commit()
        mutate(
            plan.id, "block_node", {
                "node_id": node.id, "reason_key": "review", "reason": "Read it again",
                "owner_kind": "user", "owner_id": None, "ask_artifact_id": artifact,
                "expected_revision": service._node_row(db, node.id)["revision"],
            }, actor=PlanActor(thread, OWNER_USER, None), provenance="test.review_bar",
            mutation_id=uuid.uuid4().hex, db=db,
        )
        db.commit()
    finally:
        db.close()


@pytest.fixture
def unwritable_copy_folder(integration_client):
    """A file where the copy folder belongs, so no copy can be written, whoever runs the test."""
    from infra import config

    folder = Path(config.WORKSPACE) / ".corsia" / "approved"
    aside = folder.with_name(f"approved-{uuid.uuid4().hex}")
    folder.parent.mkdir(parents=True, exist_ok=True)

    def block() -> None:
        if folder.is_dir():
            folder.rename(aside)
        folder.write_text("in the way")

    yield block
    if folder.is_file():
        folder.unlink()
    if aside.exists():
        aside.rename(folder)


def test_an_approval_with_no_hash_keeps_the_bytes_the_server_holds(integration_client):
    artifact = _asked_document(f"rb-no-hash-{uuid.uuid4().hex[:6]}")
    path = _document_of(artifact)
    path.write_bytes(b"what the file holds now\r\n")

    assert _clear(integration_client, artifact, verdict="approved", doc_sha256=None).status_code == 200

    page = _latest_page(artifact)
    assert Path(page["copy_path"]).read_bytes() == b"what the file holds now\r\n"


def test_an_approval_whose_copy_cannot_be_written_goes_through_as_not_kept(
        integration_client, unwritable_copy_folder):
    artifact = _asked_document(f"rb-unwritable-{uuid.uuid4().hex[:6]}")
    unwritable_copy_folder()

    assert _clear(integration_client, artifact, verdict="approved").status_code == 200

    page = _latest_page(artifact)
    assert page["not_kept"] and "copy_path" not in page


def test_an_approval_of_a_document_whose_file_is_gone_goes_through_as_not_kept(integration_client):
    artifact = _asked_document(f"rb-gone-{uuid.uuid4().hex[:6]}")
    _document_of(artifact).unlink()

    response = integration_client.post(f"/api/attention/{artifact}/clear", json={
        "token": OWNER_TOKEN, "outcome": "answer", "verdict": "approved",
        "hold_ids": _review(integration_client, artifact)["hold_ids"],
    })

    assert response.status_code == 200, response.text
    page = _latest_page(artifact)
    assert "No such file" in page["not_kept"] and "copy_path" not in page


def test_a_later_version_without_a_copy_is_never_read_as_the_older_copy(
        integration_client, unwritable_copy_folder):
    artifact = _asked_document(f"rb-twice-{uuid.uuid4().hex[:6]}")
    assert _clear(integration_client, artifact, verdict="approved").status_code == 200
    assert _latest_page(artifact)["copy_path"]
    _ask_again(artifact)
    _document_of(artifact).write_text("A changed proposal.")
    unwritable_copy_folder()

    assert _clear(integration_client, artifact, verdict="approved").status_code == 200

    page = _latest_page(artifact)
    assert page["not_kept"] and "copy_path" not in page


def test_a_save_of_an_approved_document_whose_copy_fails_still_saves(
        integration_client, unwritable_copy_folder):
    # A save finds its document by the identity a real registration gives a workspace file.
    artifact = _asked_document(f"rb-save-{uuid.uuid4().hex[:6]}", integration="workspace")
    assert _clear(integration_client, artifact, verdict="approved").status_code == 200
    path = _document_of(artifact)
    unwritable_copy_folder()

    saved = integration_client.put("/api/files/content", params={"token": OWNER_TOKEN},
                                   json={"path": str(path), "text": "Saved by the person."})

    assert saved.status_code == 200, saved.text
    assert path.read_text() == "Saved by the person."
    page = _latest_page(artifact)
    assert page["not_kept"] and "copy_path" not in page


def test_a_second_answer_is_stale_and_clears_nothing(integration_client):
    artifact = _asked_document(f"rb-stale-{uuid.uuid4().hex[:6]}")
    assert _clear(integration_client, artifact, verdict="approved").status_code == 200

    again = _clear(integration_client, artifact, verdict="approved")

    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "ask_stale"


def test_a_verdict_on_another_outcome_is_a_400(integration_client):
    artifact = _asked_document(f"rb-outcome-{uuid.uuid4().hex[:6]}")

    response = _clear(integration_client, artifact, outcome="dismiss", verdict="approved")

    assert response.status_code == 400


def test_an_answer_drives_the_asker_once_its_write_commits(integration_client, monkeypatch):
    from plans import public

    driven: list[tuple[str, ...]] = []

    async def drive_threads(thread_ids):
        driven.append(tuple(thread_ids))

    monkeypatch.setattr(public, "drive_threads", drive_threads)
    thread = f"rb-drive-{uuid.uuid4().hex[:6]}"
    artifact = _asked_document(thread)

    assert _clear(integration_client, artifact, verdict="approved").status_code == 200

    assert driven == [(thread,)]
