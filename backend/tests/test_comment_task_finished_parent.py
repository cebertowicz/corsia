"""A page can be answered after the plan item its task sits under is finished.

Finished work takes no new child, so the task the comments open lands after the
nearest finished parent, at the first level that is still open. Each case goes
through the route or the pass that failed: the review answer, the send button
and the due pass.
"""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from auth_fixtures import OWNER_TOKEN, OWNER_USER
from doc_feedback_helpers import add_comment, batches, seed_thread
from doceditor import feedback_batches
from infra import config
from infra.database import get_db
from plans import artifact_links, service
from plans.boundary import PlanActor, mutate
from registry import models as registry_models
from tests.plan_review_helpers import submit_review_evidence

HEADERS = {"Authorization": f"Bearer {OWNER_TOKEN}"}
FAR_FUTURE = "9999-12-31T00:00:00+00:00"


@pytest.fixture
def client(isolated_db, monkeypatch):
    from main import app
    from plans import public

    async def drive_threads(_thread_ids):
        return None

    monkeypatch.setattr(public, "drive_threads", drive_threads)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def db(isolated_db):
    connection = get_db()
    seed_thread(connection, "owner")
    seed_thread(connection, "author", title="Reviewer")
    connection.execute("UPDATE threads SET user_id=? WHERE id='owner'", (OWNER_USER,))
    connection.commit()
    yield connection
    connection.close()


def _add(db, title: str, *, kind: str = "task", parent_id: str | None = None, **fields) -> str:
    plan_id = service.ensure_plan("thread", "owner", db=db).id
    return str(service.add_node(
        plan_id, kind=kind, title=title, acceptance_criteria="done", intent=title,
        parent_id=parent_id, actor_id=None, db=db, **fields,
    ).id)


def _finish(db, *node_ids: str) -> None:
    for node_id in node_ids:
        service.transition_node(node_id, "active", actor_id=None, provenance="test", db=db)
        submit_review_evidence(node_id, db=db, actor_id="author")
        service.transition_node(
            node_id, "accepted", actor_id=None, provenance="test", db=db,
            verification_result="passed", verified_by="reviewer",
        )
    db.commit()


def _page(db, task_id: str, role: str = "result") -> str:
    # A real file: an approval names the text on screen and keeps a copy of it.
    path = Path(config.WORKSPACE) / "page.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("The page.")
    artifact_id = registry_models.register_artifact(
        integration="local", type="document", external_id=str(path), path=str(path),
        parent_thread_id="owner", title=path.name, db=db,
    )["id"]
    artifact_links.link(task_id, artifact_id, role, actor_id=None, provenance="test", db=db)
    db.commit()
    return artifact_id


def _shown_hash(db, artifact_id: str) -> str:
    """The hash the review bar sends with an approval: that of the document it shows."""
    row = db.execute("SELECT path FROM artifact_identities WHERE id=?", (artifact_id,)).fetchone()
    return hashlib.sha256(Path(row["path"]).read_bytes()).hexdigest()


def _ask(db, artifact_id: str) -> None:
    """Ask the person to review the page from a task of its own, as an agent does."""
    asker = _add(db, "Ask for the review")
    db.commit()
    mutate(
        service.ensure_plan("thread", "owner", db=db).id, "block_node", {
            "node_id": asker, "reason_key": "review", "reason": "Read the page",
            "owner_kind": "user", "owner_id": None, "ask_artifact_id": artifact_id,
            "expected_revision": service._node_row(db, asker)["revision"],
        }, actor=PlanActor("owner", OWNER_USER, None), provenance="test",
        mutation_id=uuid.uuid4().hex, db=db,
    )
    db.commit()


def _delivered(db) -> str:
    """The one task the page's comments opened; every batch reached it."""
    found = {batch["delivered_node_id"] for batch in batches(db)}
    assert len(found) == 1 and None not in found
    return str(found.pop())


def _children(db, parent_id: str | None) -> list[str]:
    plan_id = service.ensure_plan("thread", "owner", db=db).id
    return [str(row["id"]) for row in db.execute(
        "SELECT id FROM plan_nodes WHERE plan_id=? AND parent_id IS ? AND archived_at IS NULL ORDER BY order_key, id",
        (plan_id, parent_id),
    ).fetchall()]


@pytest.mark.parametrize("verdict", ["approved", "changes_requested"])
def test_an_answer_with_a_comment_is_recorded_and_delivered(client, db, verdict):
    """The person's answer succeeds, closes the ask, and its comment opens one task after the finished item."""
    phase = _add(db, "Finished phase", kind="phase")
    task = _add(db, "Write the page", parent_id=phase)
    later = _add(db, "Later work")
    artifact_id = _page(db, task)
    _finish(db, task, phase)
    _ask(db, artifact_id)
    add_comment(
        db, artifact_id, author_kind="user", author="Person", author_id=None,
        delivery_policy=feedback_batches.DOCUMENT_HELD,
    )
    review = client.get(f"/api/attention/{artifact_id}/review", headers=HEADERS).json()

    answer = client.post(f"/api/attention/{artifact_id}/clear", json={
        "token": OWNER_TOKEN, "outcome": "answer", "verdict": verdict, "hold_ids": review["hold_ids"],
        "doc_sha256": _shown_hash(db, artifact_id),
    })

    assert answer.status_code == 200, answer.text
    assert answer.json()["review"]["verdict"] == verdict
    assert client.get(f"/api/attention/{artifact_id}/review", headers=HEADERS).json()["ask_raised"] is False
    node = service.get_node(_delivered(db), db=db)
    assert node.parent_id is None and node.state == "active"
    order = _children(db, None)
    assert order.index(node.id) == order.index(phase) + 1 < order.index(later)


def test_the_send_button_delivers(client, db):
    """Sending held comments on the page succeeds too."""
    phase = _add(db, "Finished phase", kind="phase")
    task = _add(db, "Write the page", parent_id=phase)
    _add(db, "Later work")
    artifact_id = _page(db, task)
    _finish(db, task, phase)
    add_comment(
        db, artifact_id, author_kind="user", author="Person", author_id=None,
        delivery_policy=feedback_batches.DOCUMENT_HELD,
    )

    sent = client.post(
        "/api/doc-feedback/send", headers=HEADERS,
        json={"artifact_id": artifact_id, "delivery_policy": feedback_batches.DOCUMENT_HELD},
    )

    assert sent.status_code == 200, sent.text
    order = _children(db, None)
    assert order.index(_delivered(db)) == order.index(phase) + 1


@pytest.mark.parametrize("role", ["result", "attention"])
@pytest.mark.parametrize("author_kind", ["agent", "user"])
def test_a_batch_left_open_closes_on_the_next_pass(db, author_kind, role):
    """A batch that is still open once the item is finished is delivered by the ordinary due pass."""
    phase = _add(db, "Finished phase", kind="phase")
    task = _add(db, "Write the page", parent_id=phase)
    artifact_id = _page(db, task, role)
    _finish(db, task, phase)
    add_comment(
        db, artifact_id, author_kind=author_kind, author="Someone",
        author_id="author" if author_kind == "agent" else None,
    )

    feedback_batches.close_due(FAR_FUTURE, db=db)

    assert batches(db, state="open") == []
    assert service.get_node(_delivered(db), db=db).parent_id is None


def test_the_task_stays_at_the_nearest_open_level(db):
    """Only the finished parents are left: an open phase above them still holds the task."""
    outer = _add(db, "Open phase", kind="phase")
    inner = _add(db, "Finished phase", kind="phase", parent_id=outer)
    task = _add(db, "Write the page", parent_id=inner)
    after = _add(db, "Next in the open phase", parent_id=outer)
    artifact_id = _page(db, task)
    _finish(db, task, inner)
    add_comment(db, artifact_id)

    feedback_batches.close_due(FAR_FUTURE, db=db)

    assert _children(db, outer) == [inner, _delivered(db), after]


def test_a_finished_run_under_a_finished_phase(db):
    """The climb goes on past a workflow run when what holds the run is finished too."""
    phase = _add(db, "Finished phase", kind="phase")
    run = _add(
        db, "Delivery run", kind="phase", parent_id=phase,
        workflow_ref="sdlc-process", workflow_step="build", difficulty="routine",
    )
    task = _add(db, "Build it", parent_id=run)
    later = _add(db, "Later work")
    artifact_id = _page(db, task)
    _finish(db, task, run, phase)
    add_comment(db, artifact_id)

    feedback_batches.close_due(FAR_FUTURE, db=db)

    assert _children(db, None) == [phase, _delivered(db), later]


def test_an_open_parent_still_holds_the_task(db):
    """With the parent open, a finished task's page keeps its comments beside that task, as before."""
    phase = _add(db, "Open phase", kind="phase")
    task = _add(db, "Write the page", parent_id=phase)
    after = _add(db, "Next in the phase", parent_id=phase)
    artifact_id = _page(db, task)
    _finish(db, task)
    add_comment(db, artifact_id)

    feedback_batches.close_due(FAR_FUTURE, db=db)

    assert _children(db, phase) == [task, _delivered(db), after]
