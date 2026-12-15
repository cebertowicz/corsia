"""Shared-document handover names affected accounts and records consent."""

import json
import sqlite3

import pytest

from auth_fixtures import OTHER_USER
from test_document_owner_supervisor import _one_person_account, _set_owner, _view, owned_document  # noqa: F401


@pytest.mark.parametrize(("ids", "sentence"), [
    (["sam"], "Giving it to an agent hides it from sam."),
    (["sam", "lee"], "Giving it to an agent hides it from lee and sam."),
    (["sam", "lee", "kim"], "Giving it to an agent hides it from kim, lee and sam."),
    (["sam", "lee", "kim", "zoe", "amy"], "Giving it to an agent hides it from amy, kim and 3 others."),
])
def test_account_names_are_sorted_and_formatted(ids, sentence):
    from registry.document_supervisor import other_accounts, shared_access_note

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE users (id TEXT)")
    db.executemany("INSERT INTO users VALUES (?)", [(name,) for name in ["viewer", *ids]])
    assert shared_access_note(other_accounts(db, "viewer")) == sentence
    db.close()


@pytest.mark.parametrize("owner", ["ui", "project:p1"])
def test_shared_owner_cannot_be_given_to_an_agent_on_a_two_person_install(owned_document, owner):
    client, artifact_id = owned_document
    _set_owner(artifact_id, owner)
    url = f"/api/artifacts/{artifact_id}/ownership"
    sentence = f"Giving it to an agent hides it from {OTHER_USER}."
    view = _view(artifact_id)
    assert view["shared_access_note"] == sentence
    assert view["other_accounts"] == [OTHER_USER]
    assert any(choice["id"] == "agent-1" for choice in view["choices"])  # supervisor choices remain available
    refused = client.put(url, json={"owner": "agent-1"})
    assert (refused.status_code, refused.json()["detail"]) == (409, sentence + " Choose Give it anyway to go ahead.")
    assert client.put(url, json={"supervisor_thread_id": "agent-1"}).status_code == 200
    assert client.put(url, json={"owner": "user"}).status_code == 200
    _one_person_account()
    assert client.put(url, json={"owner": "agent-1"}).status_code == 200


def test_confirmed_handover_records_names_only_in_audit(owned_document, monkeypatch):
    from infra import product_events
    from infra.database import get_db
    from registry.shared_principals import artifact_owner

    client, artifact_id = owned_document
    _set_owner(artifact_id, "ui")
    events = []
    monkeypatch.setattr(product_events, "emit_product_event", lambda category, action, **kw: events.append(kw["properties"]))
    url = f"/api/artifacts/{artifact_id}/ownership"
    refused = client.put(url, json={"owner": "agent-1"})
    assert refused.status_code == 409
    db = get_db()
    assert artifact_owner(artifact_id, db=db) == "ui"
    db.close()
    result = client.put(url, json={"owner": "agent-1", "hide_from_others": True})
    assert result.status_code == 200, result.text
    db = get_db()
    row = db.execute("SELECT reason, metadata FROM artifact_registration_events WHERE artifact_id=? AND new_owner_thread_id='agent-1' ORDER BY rowid DESC LIMIT 1", (artifact_id,)).fetchone()
    assert artifact_owner(artifact_id, db=db) == "agent-1"
    assert row["reason"] == "given to an agent by the signed-in person; hidden from other accounts"
    assert json.loads(row["metadata"])["hidden_from_accounts"] == [OTHER_USER]
    assert events == [{"from": "person", "to": "agent", "hidden_from_accounts": 1}]
    assert OTHER_USER not in json.dumps(events)
    db.close()


def test_no_note_for_agent_or_single_account(owned_document):
    client, artifact_id = owned_document
    assert _view(artifact_id)["shared_access_note"] is None
    _set_owner(artifact_id, "ui")
    _one_person_account()
    assert _view(artifact_id)["shared_access_note"] is None
    response = client.put(f"/api/artifacts/{artifact_id}/ownership", json={"owner": "agent-1", "hide_from_others": True})
    assert response.status_code == 200
    from infra.database import get_db
    db = get_db()
    row = db.execute("SELECT reason, metadata FROM artifact_registration_events WHERE artifact_id=? AND new_owner_thread_id='agent-1' ORDER BY rowid DESC LIMIT 1", (artifact_id,)).fetchone()
    assert row["reason"] == "changed by the signed-in person"
    assert row["metadata"] is None
    db.close()


def test_agent_rehome_schema_cannot_set_person_confirmation():
    from tools.artifact_ownership import ArtifactRehomeTool

    assert "hide_from_others" not in ArtifactRehomeTool().parameters["properties"]
