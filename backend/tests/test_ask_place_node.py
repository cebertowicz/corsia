"""A plan row's menu reads the ask that row stands for: the same key and place Activity lists.

Every case compares the two reads on the real store, so the menu and the Activity row can't drift.
"""

from __future__ import annotations

import uuid

import pytest

from doc_feedback_helpers import add_comment, seed_document
from infra.database import write_transaction
from plans import decisions, person_comment_task, service
from tests.test_ask_pile_journeys import _asked, _withdraw
from tests.test_later_pile_places import (  # noqa: F401 -- db and person are fixtures
    AGENT, _activity, _add_user_task, _client, _draft_decision, _row, db, person,
)


def _node_ask(client, node_id: str) -> dict:
    response = client.get(f"/api/attention/places/nodes/{node_id}")
    assert response.status_code == 200, response.text
    return response.json()


def _raised(db, plan_id: str) -> dict:  # noqa: F811
    source = service.add_node(plan_id, kind="task", title="Choose", acceptance_criteria="Chosen", db=db)
    decision = _draft_decision(db, plan_id, source.id)["decision"]
    for step in (decisions.parent_review, decisions.raise_to_user):
        decision = step(decision["id"], expected_revision=decision["revision"], mutation_id=uuid.uuid4().hex,
                        actor=AGENT, provenance="test", db=db).result["decision"]
    return decision


def _task_ask(db) -> tuple[str, str]:  # noqa: F811
    node = _add_user_task(db, service.ensure_plan("thread", "owner", db=db).id)["node"]
    return node["id"], f"task:{node['id']}"


def _review_ask(db) -> tuple[str, str]:  # noqa: F811
    _, node_id, artifact_id, _ = _asked(db)
    return node_id, f"review:{artifact_id}"


def _decision_ask(db) -> tuple[str, str]:  # noqa: F811
    decision = _raised(db, service.ensure_plan("thread", "owner", db=db).id)
    return decision["node_id"], f"decision:{decision['id']}"


def test_a_documents_comment_task_names_no_ask(db, person, monkeypatch):  # noqa: F811
    """Its replies already show in Notifications, so Your tasks has no row for the menu to move."""
    doc = seed_document(db, "owner")
    root, _ = add_comment(db, doc, author_kind="user", author_id=None)
    add_comment(db, doc, author_id="owner", parent_id=root["id"])
    with write_transaction(db, scope="test_comment_ask") as conn:
        node_id = person_comment_task.reconcile(conn, doc)
    client = _client(db, monkeypatch)
    assert f"task:{node_id}" not in [item["key"] for item in _activity(client)["items"]]
    assert _node_ask(client, node_id)["ask"] is None


@pytest.mark.parametrize("make", [_task_ask, _review_ask, _decision_ask])
def test_a_plan_row_names_the_ask_activity_lists_and_follows_its_place(db, person, monkeypatch, make):  # noqa: F811
    node_id, key = make(db)
    client = _client(db, monkeypatch)

    for move in (None, {"place": "later"}, {"place": "later", "until": "2099-01-05"}, {"place": "today"}):
        if move:
            assert client.post("/api/attention/places", json={"key": key, **move}).status_code == 200
        listed, read = _row(_activity(client), key), _node_ask(client, node_id)
        assert read["ask"] == {field: listed[field] for field in ("key", "place", "place_reason")}
        assert read["node_revision"] == service._node_row(db, node_id)["revision"]
        assert read["time_zone"] == "UTC" and read["server_now"]


def test_a_row_that_is_no_ask_on_the_person_names_none(db, person, monkeypatch):  # noqa: F811
    plan = service.ensure_plan("thread", "owner", db=db)
    agents = service.add_node(plan.id, kind="task", title="Build", acceptance_criteria="Built", db=db)
    _, withdrawn, _, hold = _asked(db)
    _withdraw(db, plan.id, withdrawn, hold)
    client = _client(db, monkeypatch)
    for node_id in (agents.id, withdrawn, "no-such-node"):
        read = _node_ask(client, node_id)
        assert (read["ask"], read["node_revision"]) == (None, None)


def test_a_task_on_a_plan_no_thread_owns_names_none_as_activity_lists_none(db, person, monkeypatch):  # noqa: F811
    node_id, key = _task_ask(db)
    client = _client(db, monkeypatch)
    assert _node_ask(client, node_id)["ask"]["key"] == key
    db.execute("INSERT OR IGNORE INTO projects (id,name,created_at,updated_at) VALUES ('shared','Shared','t','t')")
    db.execute("UPDATE threads SET project_id='shared' WHERE id='owner'")
    db.execute("UPDATE plans SET owner_kind='project_scope', owner_id='shared' WHERE id=(SELECT plan_id FROM plan_nodes WHERE id=?)", (node_id,))
    # A task with no owner there reads "assignment missing", which is no ask either; this one has an owner.
    db.execute("UPDATE plan_nodes SET owner_thread_id='owner' WHERE id=?", (node_id,))
    db.commit()
    assert key not in [item["key"] for item in _activity(client)["items"]]
    assert _node_ask(client, node_id)["ask"] is None


def test_a_paused_plan_offers_no_set_aside_as_activity_lists_nothing(db, person, monkeypatch):  # noqa: F811
    node_id, key = _task_ask(db)
    db.execute("UPDATE plans SET state='paused'")
    db.commit()
    client = _client(db, monkeypatch)
    assert key not in [item["key"] for item in _activity(client)["items"]]
    assert _node_ask(client, node_id)["ask"] is None


def test_another_persons_row_and_an_agents_token_learn_nothing(db, person, monkeypatch):  # noqa: F811
    node_id, _ = _task_ask(db)
    agent = _client(db, monkeypatch, token_kind="delegate")
    assert agent.get(f"/api/attention/places/nodes/{node_id}").status_code == 403
    db.execute("INSERT INTO users (id, password_hash, created_at, password_changed_at) VALUES ('other','x','t','t')")
    db.execute("UPDATE threads SET user_id='other' WHERE id='owner'")
    db.commit()
    assert _node_ask(_client(db, monkeypatch), node_id)["ask"] is None
