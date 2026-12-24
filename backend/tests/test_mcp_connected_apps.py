from __future__ import annotations

import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from connections.app_lifecycle import create_app, create_pending_app
from connections.connected_accounts import GOOGLE_PROVIDER, create_account_for_thread
from connections.app_reach import get_app, key_entry_names
from infra.database import initialize_schema


@pytest.fixture
def connected_apps_client(monkeypatch):
    from api import connected_apps, mcp
    from infra.auth import require_user

    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.row_factory = sqlite3.Row
    initialize_schema(db)
    for project_id in ("project-a", "project-b"):
        db.execute(
            "INSERT INTO projects(id,name,created_at,updated_at) VALUES (?,?,?,?)",
            (project_id, project_id, "t", "t"),
        )
    for thread_id, project_id in (("thread-a", "project-a"), ("thread-b", "project-b"), ("workspace", None), ("outside", None)):
        db.execute(
            "INSERT INTO threads(id,user_id,project_id,created_at,updated_at) VALUES (?,?,?,?,?)",
            (thread_id, "user", project_id, "t", "t"),
        )
    db.commit()

    async def immediate(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    actor = {"id": "user", "thread_id": "thread-a", "token_kind": "internal"}
    app = FastAPI()
    app.include_router(mcp.router)
    app.dependency_overrides[require_user] = lambda: actor
    async def runtime_noop(_action: str, _app_id: str) -> dict[str, object]:
        return {"state": "disconnected", "state_since": "t", "tool_count": 0, "failure_class": None}

    monkeypatch.setattr(connected_apps, "run_in_db", immediate)
    monkeypatch.setattr(connected_apps, "_db", lambda: db)
    monkeypatch.setattr(connected_apps, "_run_app_runtime", runtime_noop)
    with TestClient(app) as client:
        yield client, db, actor
    db.close()


def test_agent_list_hides_unreached_configuration(connected_apps_client) -> None:
    client, db, _actor = connected_apps_client
    reached = create_app(
        "A", {"command": "a", "key_refs": [{"kind": "env", "name": "A_TOKEN"}]},
        {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False}, db=db,
    )
    unreachable = create_app(
        "B", {"command": "b", "key_refs": [{"kind": "env", "name": "B_TOKEN"}]},
        {"mode": "selected", "project_ids": ["project-b"], "outside_projects": False}, db=db,
    )

    response = client.get("/api/mcp/servers")

    assert response.status_code == 200
    rows = response.json()["servers"]
    by_name = {row["name"]: row for row in rows}
    assert by_name["A"]["id"] == reached["id"]
    assert by_name["A"]["config"]["command"] == "a"
    assert by_name["A"]["key_refs"] == [{"kind": "env", "name": "A_TOKEN", "set": False}]
    assert by_name["A"]["on_here"] is True
    assert by_name["A"]["next_step"] == (
        "A lost its connection. Open A in Settings › Connected apps and press Reconnect."
    )
    assert by_name["B"] == {
        "name": "B", "state": "disconnected", "on_here": False,
        "next_step": "B is turned off for this project; ask the person to turn it on in Connected apps.",
    }

    refused = client.patch(
        f"/api/mcp/servers/{unreachable['id']}",
        json={"config": {"command": "changed"}, "key_refs": [], "expected_revision": 1},
    )
    assert refused.status_code == 403


def test_key_store_entry_names_reach_the_persons_list_and_never_an_agents(connected_apps_client) -> None:
    client, db, actor = connected_apps_client
    app = create_app(
        "A", {"command": "a", "key_refs": [{"kind": "env", "name": "A_TOKEN"}]},
        {"mode": "all", "project_ids": [], "outside_projects": False}, db=db,
    )
    (entry,) = key_entry_names(app["id"], get_app(app["id"], db=db)["config"])

    agent_ref = client.get("/api/mcp/servers").json()["servers"][0]["key_refs"]
    assert agent_ref == [{"kind": "env", "name": "A_TOKEN", "set": False}]
    assert entry not in str(client.get("/api/mcp/servers").json()["servers"])

    actor.clear()
    actor.update({"id": "user", "token_kind": "session"})
    person_ref = client.get("/api/mcp/servers").json()["servers"][0]["key_refs"]
    assert person_ref == [{"kind": "env", "name": "A_TOKEN", "entry": entry, "set": False}]


def test_connected_app_key_status_matches_credentials_when_value_is_lost(connected_apps_client, monkeypatch, tmp_path):
    from infra import config, key_store, key_store_values

    client, db, actor = connected_apps_client
    monkeypatch.setattr(config, 'STATE_ROOT', tmp_path)
    app = create_app(
        'Maps', {'command': 'maps', 'key_refs': [{'kind': 'env', 'name': 'MAPS_KEY'}]},
        {'mode': 'all', 'project_ids': [], 'outside_projects': False}, db=db,
    )
    (entry,) = key_entry_names(app['id'], get_app(app['id'], db=db)['config'])
    key_store.set_value(entry, 'disposable-value', db=db)
    actor.update({'id': 'user', 'token_kind': 'session'})

    def states():
        credential = key_store.entry_metadata(entry, db=db)['is_set']
        app_ref = client.get('/api/mcp/servers').json()['servers'][0]['key_refs'][0]['set']
        return credential, app_ref

    assert states() == (True, True)
    (key_store_values.keys_dir() / key_store_values.VALUES_FILE).unlink()
    assert db.execute('SELECT value_ref FROM key_store_entries WHERE name=?', (entry,)).fetchone()[0]
    assert states() == (False, False)


def test_server_list_checks_all_key_presence_under_one_store_lock(connected_apps_client, monkeypatch, tmp_path):
    from infra import config, key_store, key_store_values

    client, db, actor = connected_apps_client
    monkeypatch.setattr(config, 'STATE_ROOT', tmp_path)
    for name in ('Maps', 'Calendar', 'Notes'):
        app = create_app(
            name, {**({'url': 'https://notes.example.test/mcp'} if name == 'Notes' else {'command': name.lower()}),
                   'key_refs': [{'kind': 'env', 'name': 'KEY'}]},
            {'mode': 'all', 'project_ids': [], 'outside_projects': False}, db=db,
        )
        (entry,) = key_entry_names(app['id'], get_app(app['id'], db=db)['config'])
        if name != 'Notes':
            key_store.set_value(entry, 'disposable-value', db=db)
    actor.update({'id': 'user', 'token_kind': 'session'})
    original_lock = key_store_values._lock

    class CountingLock:
        count = 0

        def __enter__(self):
            self.count += 1
            original_lock.acquire()

        def __exit__(self, *_args):
            original_lock.release()

    lock = CountingLock()
    monkeypatch.setattr(key_store_values, '_lock', lock)
    original_present = key_store_values.present
    presence_lock_counts = []

    def counted_present(*args, **kwargs):
        before = lock.count
        result = original_present(*args, **kwargs)
        presence_lock_counts.append(lock.count - before)
        return result

    monkeypatch.setattr(key_store_values, 'present', counted_present)
    response = client.get('/api/mcp/servers')
    assert response.status_code == 200
    assert {row['name']: row['key_refs'][0]['set'] for row in response.json()['servers']} == {
        'Maps': True, 'Calendar': True, 'Notes': False,
    }
    assert presence_lock_counts == [1]


def test_agent_state_guidance_uses_the_persons_connected_apps_words():
    from api.connected_app_rows import _agent_next_step

    place = "Research's Connected apps"
    cases = {
        "awaiting_approval": "Ask the person to approve GitHub in Research's Connected apps.",
        "expired": (
            "My request to connect GitHub expired after seven days without an answer. "
            "Do you still want it? If so, I'll send it again."
        ),
        "connecting": "Wait for the connection attempt to finish.",
        "working": 'Load its tools with tools_load(server="GitHub").',
        "needs_token": (
            "GitHub needs a key. Ask the person to open Settings › Credentials, find the GitHub key card, and press Set. "
            "Please don't paste it here."
        ),
        "token_rejected": (
            "GitHub didn't accept its key. Ask the person to open Settings › Credentials, find the GitHub key card, "
            "and press Replace."
        ),
        "disconnected": "GitHub lost its connection. Open GitHub in Research's Connected apps and press Reconnect.",
        "failed": (
            "Reconnect GitHub once. If it fails again, tell the person: GitHub couldn't connect: no response. "
            "I tried once more and it still didn't connect. Open GitHub in Research's Connected apps to see why."
        ),
    }

    for state, expected in cases.items():
        assert _agent_next_step(
            "GitHub", state, "timed_out", [{"kind": "env", "name": "GITHUB_TOKEN", "set": False}],
            on_here=True, place=place,
        ) == expected
    for failure_class, plain_cause in {
        "cannot_start": "app didn't start",
        "runtime_download_failed": "download failed",
        "timed_out": "no response",
        "protocol_error": "not compatible",
        "name_collision": "clashes with another app",
    }.items():
        step = _agent_next_step("GitHub", "failed", failure_class, [], on_here=True, place=place)
        assert plain_cause in step
        assert failure_class not in step


def test_agent_proposal_needs_person_and_preserves_active_config(connected_apps_client) -> None:
    client, db, actor = connected_apps_client
    original = create_app(
        "A", {"command": "old", "key_refs": []},
        {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False}, db=db,
    )

    proposal = client.patch(
        f"/api/mcp/servers/{original['id']}",
        json={"config": {"command": "new"}, "key_refs": [], "expected_revision": 1},
    )
    assert proposal.status_code == 200
    assert get_app(original["id"], db=db)["config"]["command"] == "old"
    assert get_app(original["id"], db=db)["state"] == "awaiting_approval"

    refused = client.post(f"/api/mcp/servers/{original['id']}/approve")
    assert refused.status_code == 403

    actor.clear()
    actor.update({"id": "user", "token_kind": "session"})
    accepted = client.post(f"/api/mcp/servers/{original['id']}/approve", json={"expected_revision": 2})
    assert accepted.status_code == 200
    approved = get_app(original["id"], db=db)
    assert approved["config"]["command"] == "new"
    assert approved["state"] == "disconnected"




def test_agent_create_uses_server_thread_scope_and_refuses_reach(connected_apps_client) -> None:
    client, _db, _actor = connected_apps_client
    refused = client.post(
        "/api/mcp/servers",
        json={
            "name": "A", "config": {"command": "a"}, "key_refs": [],
            "reach": {"mode": "all", "project_ids": [], "outside_projects": False},
        },
    )
    assert refused.status_code == 403

    created = client.post(
        "/api/mcp/servers",
        json={"name": "A", "config": {"command": "a"}, "key_refs": []},
    )
    assert created.status_code == 201
    assert created.json()["reach"] == {
        "mode": "selected", "project_ids": ["project-a"], "outside_projects": False,
    }


def test_person_can_create_an_all_projects_app_with_the_frontend_body(connected_apps_client) -> None:
    client, _db, actor = connected_apps_client
    actor.clear()
    actor.update({"id": "user", "token_kind": "session"})
    body = {
        "name": "Files", "config": {"command": "npx -y @example/app"}, "key_refs": [],
        "reach": {"mode": "all", "project_ids": [], "outside_projects": False},
    }

    created = client.post("/api/mcp/servers", json=body)

    assert created.status_code == 201
    assert created.json()["reach"] == body["reach"]


@pytest.mark.parametrize("config", [{"url": "https://mcp.example/mcp"}, {"command": "npx -y @example/app"}])
def test_connecting_an_app_answers_with_the_row_the_list_shows(connected_apps_client, config) -> None:
    """Settings draws the new row from this answer, so its name and sign-in facts can't wait for a reload."""
    client, _db, actor = connected_apps_client
    actor.clear()
    actor.update({"id": "user", "token_kind": "session"})

    created = client.post("/api/mcp/servers", json={
        "name": "Linear", "config": config, "key_refs": [],
        "reach": {"mode": "all", "project_ids": [], "outside_projects": False},
    })

    assert created.status_code == 201
    answer = created.json()
    assert answer["name"] == "Linear"
    assert ("sign_in" in answer) == ("url" in config)
    [listed] = client.get("/api/mcp/servers").json()["servers"]
    # Only this answer carries the notice for a local app, and the runtime stamps its own time on the state it reached.
    assert ("notice" in answer) == ("command" in config)
    answer.pop("notice", None)
    assert {**answer, "state_since": None} == {**listed, "state_since": None}


def test_a_name_another_app_has_is_refused_as_a_class_the_dialog_can_explain(connected_apps_client) -> None:
    client, _db, actor = connected_apps_client
    actor.clear()
    actor.update({"id": "user", "token_kind": "session"})
    body = {
        "name": "Files", "config": {"command": "npx -y @example/app"}, "key_refs": [],
        "reach": {"mode": "all", "project_ids": [], "outside_projects": False},
    }
    assert client.post("/api/mcp/servers", json=body).status_code == 201

    refused = client.post("/api/mcp/servers", json=body)

    assert refused.status_code == 422
    assert refused.json()["detail"] == {"failure_class": "name_collision"}


@pytest.mark.parametrize("body,remedy", [
    ({"name": "GitHub", "config": {}}, "needs the command"),
    ({"name": "GitHub", "config": {"name": "GitHub"}}, "needs the command"),
    ({"name": "GitHub", "config": {"command": "npx", "args": "-y pkg"}}, "args must be a list"),
    ({"name": "GitHub", "config": {"command": "npx", "key_refs": ["github"]}}, "beside config"),
    ({"name": "GitHub", "config": {"command": "npx"}, "key_refs": ["github"]}, "env or header names"),
])
def test_unrunnable_proposal_is_refused_with_the_body_shape(connected_apps_client, body, remedy) -> None:
    client, db, _actor = connected_apps_client

    refused = client.post("/api/mcp/servers", json=body)

    assert refused.status_code == 422
    assert remedy in refused.json()["detail"]
    assert '"key_refs": [{"kind": "env"' in refused.json()["detail"]
    assert db.execute("SELECT COUNT(*) FROM connected_apps").fetchone()[0] == 0
    created = client.post("/api/mcp/servers", json={
        "name": "GitHub", "config": {"command": "npx", "args": ["-y", "pkg"]},
        "key_refs": [{"kind": "env", "name": "GITHUB_TOKEN"}],
    })
    assert created.status_code == 201


@pytest.mark.parametrize("person", [False, True])
def test_config_refuses_asked_by_thread_id_on_create_and_update(connected_apps_client, person) -> None:
    client, db, actor = connected_apps_client
    if person:
        actor.clear()
        actor.update({"id": "user", "token_kind": "session"})
    payload = {"command": "app", "asked_by_thread_id": "thread-b"}

    created = client.post("/api/mcp/servers", json={"name": "A", "config": payload, "key_refs": []})

    assert created.status_code == 422
    app = create_app(
        "Existing", {"command": "app", "key_refs": []},
        {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False}, db=db,
    )
    updated = client.patch(
        f"/api/mcp/servers/{app['id']}",
        json={"config": payload, "key_refs": [], "expected_revision": 1},
    )

    assert updated.status_code == 422


def test_workspace_corsia_proposes_an_app_for_all_projects(connected_apps_client) -> None:
    client, db, actor = connected_apps_client
    actor["thread_id"] = "workspace"
    db.execute(
        "INSERT INTO settings(key,value,updated_at) VALUES ('corsia_agent_thread_id', ?, 't')",
        ('{"session_id":"workspace"}',),
    )
    db.commit()

    created = client.post(
        "/api/mcp/servers", json={"name": "Workspace app", "config": {"command": "app"}, "key_refs": []},
    )

    assert created.status_code == 201
    assert created.json()["reach"] == {"mode": "all", "project_ids": [], "outside_projects": False}


@pytest.mark.parametrize(
    ("thread_id", "expected"),
    [
        ("workspace", {"mode": "all", "project_ids": [], "outside_projects": False}),
        ("thread-a", {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False}),
        ("outside", {"mode": "selected", "project_ids": [], "outside_projects": True}),
    ],
)
def test_agent_added_apps_and_accounts_have_the_same_reach(connected_apps_client, thread_id, expected) -> None:
    client, db, actor = connected_apps_client
    db.execute(
        "INSERT INTO settings(key,value,updated_at) VALUES ('corsia_agent_thread_id', ?, 't')",
        ('{"session_id":"workspace"}',),
    )
    db.commit()
    actor["thread_id"] = thread_id

    app = client.post("/api/mcp/servers", json={"name": f"{thread_id} app", "config": {"command": "app"}, "key_refs": []})
    account = create_account_for_thread(GOOGLE_PROVIDER,
        f"{thread_id}@example.test", actor_thread_id=thread_id, created_by=("agent", thread_id), db=db,
    )

    assert app.status_code == 201
    assert app.json()["reach"] == account["reach"] == expected


def test_workspace_agent_asked_by_provenance_is_server_resolved(connected_apps_client) -> None:
    client, db, actor = connected_apps_client
    actor["thread_id"] = "workspace"
    db.execute("UPDATE threads SET title='Asked agent' WHERE id='thread-a'")
    db.execute(
        "INSERT INTO settings(key,value,updated_at) VALUES ('corsia_agent_thread_id', ?, 't')",
        ('{"session_id":"workspace"}',),
    )
    db.commit()

    response = client.post(
        "/api/mcp/servers",
        json={"name": "A", "config": {"command": "a"}, "key_refs": [], "asked_by_thread_id": "thread-a"},
    )

    assert response.status_code == 201
    row = get_app(response.json()["id"], db=db)
    assert row["asked_by"] == {"name": "Asked agent", "project": "project-a"}
    assert row["asked_by_claim"] == "agent"

    actor["thread_id"] = "thread-a"
    refused = client.post(
        "/api/mcp/servers",
        json={"name": "B", "config": {"command": "b"}, "key_refs": [], "asked_by_thread_id": "thread-b"},
    )
    assert refused.status_code == 403
    actor["thread_id"] = "workspace"
    unknown = client.post(
        "/api/mcp/servers",
        json={"name": "C", "config": {"command": "c"}, "key_refs": [], "asked_by_thread_id": "missing"},
    )
    assert unknown.status_code == 422


def test_local_app_connect_returns_the_approved_this_computer_notice(connected_apps_client) -> None:
    client, _db, actor = connected_apps_client
    actor.clear()
    actor.update({"id": "user", "token_kind": "session"})

    response = client.post(
        "/api/mcp/servers",
        json={
            "name": "A", "config": {"command": "a"}, "key_refs": [],
            "reach": {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False},
        },
    )

    assert response.status_code == 201
    assert response.json()["state"] == "disconnected"
    assert response.json()["failure_class"] is None
    assert response.json()["notice"] == (
        "It can do anything you can do on the computer it runs on, except open CORSIA’s own files and saved keys. "
        "Connect only apps you trust."
    )


def test_persisted_route_changes_use_the_stable_app_runtime_seam(connected_apps_client, monkeypatch) -> None:
    from api import connected_apps
    import tools.connected_apps_runtime as connected_runtime

    client, _db, actor = connected_apps_client
    actions: list[tuple[str, str]] = []

    async def record(action: str, app_id: str) -> dict[str, object]:
        actions.append((action, app_id))
        return {"state": "working", "state_since": "t", "tool_count": 1, "failure_class": None}

    async def restart_after_saved_write(app_id: str) -> None:
        await record("restart", app_id)

    monkeypatch.setattr(connected_apps, "_run_app_runtime", record)
    monkeypatch.setattr(connected_runtime, "restart_after_saved_write", restart_after_saved_write)
    actor.clear()
    actor.update({"id": "user", "token_kind": "session"})
    created = client.post(
        "/api/mcp/servers",
        json={
            "name": "A", "config": {"command": "old"}, "key_refs": [],
            "reach": {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False},
        },
    )
    assert created.status_code == 201
    app_id = created.json()["id"]
    changed = client.patch(
        f"/api/mcp/servers/{app_id}",
        json={"config": {"command": "new"}, "key_refs": [], "expected_revision": 1},
    )
    assert changed.status_code == 200
    removed = client.delete(f"/api/mcp/servers/{app_id}")
    assert removed.status_code == 200
    assert actions == [("connect", app_id), ("restart", app_id), ("remove", app_id)]


def test_human_edit_restarts_the_app_without_the_reconnect_limit(connected_apps_client, monkeypatch) -> None:
    from api import connected_apps
    import tools.connected_apps_runtime as connected_runtime

    client, db, actor = connected_apps_client
    actor.clear()
    actor.update({"id": "user", "token_kind": "session"})
    app = create_app(
        "A", {"command": "old", "key_refs": []},
        {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False}, db=db,
    )
    actions: list[tuple[str, str]] = []

    async def runtime(action: str, app_id: str) -> dict[str, object]:
        actions.append((action, app_id))
        return {"state": "working", "state_since": "now", "tool_count": 1, "failure_class": None}

    monkeypatch.setattr(connected_runtime, "apply_connected_app_runtime", runtime)

    response = client.patch(
        f"/api/mcp/servers/{app['id']}",
        json={"config": {"command": "new"}, "key_refs": [], "expected_revision": 1},
    )

    assert response.status_code == 200, response.text
    assert get_app(app["id"], db=db)["config"]["command"] == "new"
    assert actions == [("restart", app["id"])]


def test_reconnect_uses_the_app_runtime_and_returns_its_live_state(connected_apps_client, monkeypatch) -> None:
    from api import connected_apps

    client, db, actor = connected_apps_client
    app = create_app(
        "A", {"command": "a", "key_refs": []},
        {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False}, db=db,
    )
    calls = []

    async def reconnect(action: str, app_id: str) -> dict[str, object]:
        calls.append((action, app_id))
        return {"state": "working", "state_since": "now", "tool_count": 2, "failure_class": None}

    monkeypatch.setattr(connected_apps, "_run_app_runtime", reconnect)
    response = client.post(f"/api/mcp/servers/{app['id']}/reconnect")

    assert response.status_code == 200
    assert response.json() == {
        "id": app["id"], "state": "working", "state_since": "now", "tool_count": 2, "failure_class": None,
    }
    assert calls == [("reconnect", app["id"])]


def test_expired_proposal_is_listed_and_cannot_be_approved(connected_apps_client) -> None:
    client, db, actor = connected_apps_client
    db.execute("UPDATE threads SET title='Planning' WHERE id='thread-a'")
    db.commit()
    proposal = create_pending_app(
        "A", {"command": "a", "key_refs": []},
        {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False},
        actor_thread_id="thread-a", db=db,
    )
    db.execute("UPDATE connected_apps SET state_since='2000-01-01T00:00:00' WHERE id=?", (proposal["id"],))
    db.commit()

    listed = client.get("/api/mcp/servers")
    assert listed.status_code == 200
    row = listed.json()["servers"][0]
    assert row["id"] == proposal["id"]
    assert row["state"] == "expired"
    assert row["config"] == {"command": "a"}
    assert row["key_refs"] == []
    assert row["pending_actor_name"] == "Planning"
    assert row["on_here"] is True

    actor.clear()
    actor.update({"id": "user", "token_kind": "session"})
    refused = client.post(f"/api/mcp/servers/{proposal['id']}/approve", json={"expected_revision": 1})
    assert refused.status_code == 409
    assert refused.json()["detail"] == "This request expired after seven days. Ask Planning to send it again."
    assert db.execute("SELECT 1 FROM connected_apps WHERE id=?", (proposal["id"],)).fetchone() is None

    dismissed = create_pending_app(
        "B", {"command": "b", "key_refs": []},
        {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False},
        actor_thread_id="thread-a", db=db,
    )
    db.execute("UPDATE connected_apps SET state_since='2000-01-01T00:00:00' WHERE id=?", (dismissed["id"],))
    db.commit()
    decline = client.post(f"/api/mcp/servers/{dismissed['id']}/decline")
    assert decline.status_code == 200
    assert decline.json() == {"id": dismissed["id"], "removed": True}


def test_human_reach_change_is_revision_checked_and_key_refs_never_accept_values(connected_apps_client) -> None:
    client, db, actor = connected_apps_client
    actor.clear()
    actor.update({"id": "user", "token_kind": "session"})
    app = create_app(
        "A", {"command": "a", "key_refs": []},
        {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False}, db=db,
    )

    changed = client.put(
        f"/api/mcp/servers/{app['id']}/reach",
        json={
            "expected_revision": 1,
            "reach": {"mode": "selected", "project_ids": ["project-b"], "outside_projects": False},
        },
    )
    assert changed.status_code == 200
    assert changed.json()["reach"]["project_ids"] == ["project-b"]

    invalid_ref = client.post(
        "/api/mcp/servers",
        json={
            "name": "B", "config": {"command": "b"},
            "key_refs": [{"kind": "env", "name": "B_TOKEN", "value": "not-allowed"}],
            "reach": {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False},
        },
    )
    assert invalid_ref.status_code == 422


def test_connected_app_add_and_edit_never_persist_a_literal_credential(connected_apps_client) -> None:
    client, db, actor = connected_apps_client
    actor.clear()
    actor.update({"id": "user", "token_kind": "session"})
    literal = "must-never-reach-config-storage"
    reach = {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False}

    rejected_add = client.post(
        "/api/mcp/servers",
        json={"name": "A", "config": {"command": "a", "env": {"SERVICE_TOKEN": literal}}, "key_refs": [], "reach": reach},
    )
    assert rejected_add.status_code == 422
    created = client.post(
        "/api/mcp/servers",
        json={"name": "A", "config": {"command": "a"}, "key_refs": [{"kind": "env", "name": "SERVICE_TOKEN"}], "reach": reach},
    )
    assert created.status_code == 201
    rejected_edit = client.patch(
        f"/api/mcp/servers/{created.json()['id']}",
        json={"config": {"command": "b", "env": {"SERVICE_TOKEN": literal}}, "key_refs": [], "expected_revision": 1},
    )
    assert rejected_edit.status_code == 422

    persisted = "".join(
        row[0] for row in db.execute("SELECT config_json FROM connected_apps").fetchall()
    ) + "".join(row[0] for row in db.execute("SELECT value FROM settings").fetchall())
    assert literal not in persisted


def test_delete_removes_only_a_persons_stable_app_keys(connected_apps_client) -> None:
    client, db, actor = connected_apps_client
    reach = {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False}
    config = {"command": "a", "key_refs": [{"kind": "env", "name": "SERVICE_TOKEN"}]}
    agent_app = create_app("Agent app", config, reach, db=db)
    agent_key = key_entry_names(agent_app["id"], config).pop()
    db.commit()

    deleted_by_agent = client.delete(f"/api/mcp/servers/{agent_app['id']}")

    assert deleted_by_agent.status_code == 200
    assert db.execute("SELECT 1 FROM connected_apps WHERE id=?", (agent_app["id"],)).fetchone() is None
    assert db.execute("SELECT 1 FROM key_store_entries WHERE name=?", (agent_key,)).fetchone() is not None

    person_app = create_app("Person app", config, reach, db=db)
    person_key = key_entry_names(person_app["id"], config).pop()
    db.commit()
    actor.clear()
    actor.update({"id": "user", "token_kind": "session"})

    deleted_by_person = client.delete(f"/api/mcp/servers/{person_app['id']}")

    assert deleted_by_person.status_code == 200
    assert db.execute("SELECT 1 FROM key_store_entries WHERE name=?", (person_key,)).fetchone() is None

    rolled_back_app = create_app("Rollback app", config, reach, db=db)
    rolled_back_key = key_entry_names(rolled_back_app["id"], config).pop()
    db.execute(
        "CREATE TRIGGER prevent_app_delete BEFORE DELETE ON connected_apps "
        f"WHEN OLD.id='{rolled_back_app['id']}' BEGIN SELECT RAISE(ABORT, 'injected'); END"
    )
    db.commit()

    rejected = client.delete(f"/api/mcp/servers/{rolled_back_app['id']}")

    assert rejected.status_code == 422
    assert db.execute("SELECT 1 FROM connected_apps WHERE id=?", (rolled_back_app["id"],)).fetchone() is not None
    assert db.execute("SELECT 1 FROM key_store_entries WHERE name=?", (rolled_back_key,)).fetchone() is not None


def test_audit_is_durable_and_records_only_actor_app_action_and_reach(connected_apps_client) -> None:
    client, db, actor = connected_apps_client
    actor.clear()
    actor.update({"id": "person", "token_kind": "session"})
    created = client.post(
        "/api/mcp/servers",
        json={
            "name": "Audited", "config": {"command": "a"},
            "key_refs": [{"kind": "header", "name": "SERVICE_TOKEN"}],
            "reach": {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False},
        },
    )
    assert created.status_code == 201
    app_id = created.json()["id"]
    changed = client.put(
        f"/api/mcp/servers/{app_id}/reach",
        json={
            "expected_revision": 1,
            "reach": {"mode": "selected", "project_ids": ["project-b"], "outside_projects": False},
        },
    )
    assert changed.status_code == 200

    rows = db.execute(
        "SELECT actor_kind,actor_id,app_id,action,reach_from_json,reach_to_json "
        "FROM connected_app_audit WHERE app_id=? ORDER BY id",
        (app_id,),
    ).fetchall()

    assert [tuple(row[:4]) for row in rows] == [
        ("person", "person", app_id, "add"),
        ("person", "person", app_id, "reach_change"),
    ]
    assert rows[0][4] is None
    assert rows[0][5] == '{"mode":"selected","outside_projects":false,"project_ids":["project-a"]}'
    assert rows[1][4] == '{"mode":"selected","outside_projects":false,"project_ids":["project-a"]}'
    assert rows[1][5] == '{"mode":"selected","outside_projects":false,"project_ids":["project-b"]}'
    assert "SERVICE_TOKEN" not in "".join(value or "" for row in rows for value in row[4:])


def test_conductor_policy_blocks_agent_approval_routes() -> None:
    from tools.conductor_api_policy import off_limits

    assert off_limits("/api/mcp/servers/app-id/approve", "POST")
    assert off_limits("/api/mcp/servers/app-id/decline", "POST")


def test_reconnect_endpoint_authorizes_and_returns_the_runtime_state(connected_apps_client) -> None:
    client, db, actor = connected_apps_client
    app = create_app(
        "A", {"command": "a", "key_refs": []},
        {"mode": "selected", "project_ids": ["project-a"], "outside_projects": False}, db=db,
    )

    deferred = client.post(f"/api/mcp/servers/{app['id']}/reconnect")

    assert deferred.status_code == 200
    assert deferred.json() == {
        "id": app["id"], "state": "disconnected", "state_since": "t", "tool_count": 0, "failure_class": None,
    }

    actor["thread_id"] = "thread-b"
    refused = client.post(f"/api/mcp/servers/{app['id']}/reconnect")

    assert refused.status_code == 403
