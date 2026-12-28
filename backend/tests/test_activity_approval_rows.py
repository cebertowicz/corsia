"""A waiting saved-login or saved-item fill approval is an Activity row until the person answers it."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import infra.saved_login_fills as fills
from auth_fixtures import OTHER_USER as OTHER_PERSON, OWNER_USER as PERSON
from host_access.decision_capability import INTERACTIVE_UI_HEADER, USER_DECISION_HEADER
from infra import key_store, saved_item_fills, saved_logins
from infra.database import get_db

THREAD = "agent-thread"
THEIR_THREAD = "their-thread"
SITE = "https://portal.example.org"


@pytest.fixture
def world(isolated_db, tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setattr("infra.config.STATE_ROOT", root)
    monkeypatch.setattr(fills, "_approvals", {})
    nudges: list[dict] = []
    from infra.state import ws
    monkeypatch.setattr(ws, "broadcast_to_user", lambda user_id, message: nudges.append(message))
    db = get_db()
    db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p1','Books','t','t')")
    db.executemany(
        "INSERT INTO threads (id,user_id,title,project_id,spawned_by,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
        [(THREAD, PERSON, "Bookkeeper", "p1", None, "t", "t"), (THEIR_THREAD, OTHER_PERSON, "Theirs", None, None, "t", "t")],
    )
    db.commit()
    db.close()
    login = saved_logins.save_login(site="https://example.com", username="me@example.com", password="pw-sentinel", saved_by=PERSON)
    key_store.add_entry("member-number", "Member number", "", added_by_thread_id=None, added_by_name=None)
    key_store.set_value("member-number", "item-sentinel")
    return {"login": login, "nudges": nudges}


def _rows(user=PERSON, project_id=None):
    from api.attention import activity_lists
    db = get_db()
    try:
        rows = activity_lists(db, user, project_id=project_id, view="activity")[0]
    finally:
        db.close()
    return [row for row in rows if row["kind"] == "approval"]


def _decide(verb, row, **extra):
    operation = fills.approve_fill if verb == "approve" else fills.deny_fill
    return operation(row["id"], user_id=PERSON, revision=row["revision"], application_hash=row["application_hash"], **extra)


def test_a_raised_login_fill_is_a_row_until_approved(world):
    request = fills.request_fill(THREAD, world["login"])
    [row] = _rows()
    assert row["key"] == f"approval:fill:{request['id']}" and row["renderer"] == "approval"
    assert row["title"] == "On example.com, sign in as me@example.com"
    assert row["raised_at"] == request["created_at"]
    assert row["source"] == {"thread_id": THREAD, "thread_label": "Bookkeeper", "project_id": "p1",
                             "project_label": "Books", "parent_reviewed": False}
    assert row["detail"]["id"] == request["id"] and row["detail"]["state"] == "awaiting_user"
    assert "pw-sentinel" not in repr(row)
    _decide("approve", request, duration_seconds=600)
    assert _rows() == []  # a live grant is not waiting on the person


def test_a_denied_request_leaves(world):
    request = fills.request_fill(THREAD, world["login"])
    assert len(_rows()) == 1
    _decide("deny", request)
    assert _rows() == []


def test_a_saved_item_fill_is_listed_by_its_label(world):
    request = saved_item_fills.request_item_fill(THREAD, "member-number", SITE)
    [row] = _rows()
    assert row["key"] == f"approval:fill:{request['id']}"
    assert row["title"] == "On example.org, fill in Member number"
    assert row["detail"]["fill_kind"] == "item" and "item-sentinel" not in repr(row)


def test_a_long_title_is_kept_whole_never_cut_with_an_ellipsis(world):
    from infra.activity_approval_rows import fill_title

    username = "accounts.payable.regional.office." + "x" * 180 + "@international-trade-association-example.org"
    login = saved_logins.save_login(site="https://example.com", username=username, password="pw-sentinel", saved_by=PERSON)
    fills.request_fill(THREAD, login)
    [row] = _rows()
    assert len(row["title"]) > 200
    assert row["title"] == f"On example.com, sign in as {username}"
    assert "…" not in row["title"]
    longest = "u" * saved_logins.USERNAME_MAX
    whole = fill_title({"domain": "d" * 253, "site": "", "fill_kind": "login", "username": longest})
    assert whole == f"On {'d' * 253}, sign in as {longest}"
    assert fill_title({"domain": "example.com", "site": "", "fill_kind": "item", "item_label": "A  label\n here"}) == "On example.com, fill in A label here"


def test_another_persons_request_is_never_listed(world):
    login = saved_logins.save_login(site="https://example.net", username="them",
                                    password="test-password-only", saved_by=OTHER_PERSON)
    request = fills.request_fill(THEIR_THREAD, login)
    assert _rows() == []
    assert len(_rows(OTHER_PERSON)) == 1
    assert _rows(OTHER_PERSON)[0]["detail"]["id"] == request["id"]


def test_a_request_leaves_when_its_login_is_deleted(world):
    fills.request_fill(THREAD, world["login"])
    fills.end_for_login(world["login"], deleted=True)
    assert _rows() == []


def test_the_project_scope_applies(world):
    fills.request_fill(THREAD, world["login"])
    assert len(_rows(project_id="p1")) == 1
    from api.attention import activity_lists
    db = get_db()
    try:
        db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p2','Other','t','t')")
        assert [r for r in activity_lists(db, PERSON, project_id="p2", view="activity")[0] if r["kind"] == "approval"] == []
    finally:
        db.close()


def test_raising_and_answering_nudge_the_open_app_to_re_read(world):
    request = fills.request_fill(THREAD, world["login"])
    assert any(m["type"] == "host_access_changed" and m["lease_id"] == request["id"] for m in world["nudges"])
    world["nudges"].clear()
    _decide("deny", request)
    assert any(m["type"] == "host_access_changed" for m in world["nudges"])


def test_the_queue_route_carries_the_decision_capability_only_for_the_persons_app_and_the_row_leaves_when_answered(
        world, monkeypatch):
    from api import attention as api_attention
    from api import host_access
    from tests.test_attention_queue_api import _immediate

    monkeypatch.setattr(api_attention, "run_read", _immediate)
    request = fills.request_fill(THREAD, world["login"])
    queue = FastAPI()
    queue.include_router(api_attention.router)
    queue.dependency_overrides[api_attention.require_user] = lambda: {"id": PERSON, "token_kind": "session"}
    client = TestClient(queue)
    plain = client.get("/api/attention/queue?view=activity").json()
    [plain_row] = [r for r in plain["items"] if r["kind"] == "approval"]
    assert "decision_capability" not in plain_row["detail"]
    shown = client.get("/api/attention/queue?view=activity", headers={INTERACTIVE_UI_HEADER: "1"}).json()
    [row] = [r for r in shown["items"] if r["kind"] == "approval"]
    assert plain["count"] == shown["count"] == 1 and row["detail"]["decision_capability"]

    answer = FastAPI()
    answer.include_router(host_access.router)
    answer.dependency_overrides[host_access.require_user] = lambda: {"id": PERSON, "token_kind": "session"}
    answer.dependency_overrides[host_access.require_human_user] = lambda: {"id": PERSON, "token_kind": "session"}
    done = TestClient(answer).post(
        f"/api/host-access/leases/fills/{request['id']}/approve",
        json={"revision": row["detail"]["revision"], "application_hash": row["detail"]["application_hash"],
              "duration_seconds": 600},
        headers={USER_DECISION_HEADER: row["detail"]["decision_capability"]},
    )
    assert done.status_code == 200, done.text
    after = client.get("/api/attention/queue?view=activity", headers={INTERACTIVE_UI_HEADER: "1"}).json()
    assert after["items"] == [] and after["count"] == 0


def test_a_live_timed_grant_that_was_approved_is_not_a_row(world):
    request = fills.request_fill(THREAD, world["login"])
    assert len(_rows()) == 1
    _decide("approve", request, duration_seconds=600)
    live = [item for item in fills.listed(PERSON, None) if item["id"] == request["id"]]
    assert live and live[0]["state"] != "awaiting_user"  # the grant is still running
    assert _rows() == []


def test_the_agent_rank_read_lists_the_row_by_key_and_title_and_carries_no_capability(world):
    import json

    from api.attention import activity_queue
    from tools.attention_place import split_version
    from tools.attention_rank import _read

    request = fills.request_fill(THREAD, world["login"])
    db = get_db()
    try:
        rows, _, _ = activity_queue(db, PERSON, project_id=None, view="activity")
        text = _read(db, THREAD, PERSON, "all", rows)
    finally:
        db.close()
    [item] = [i for i in json.loads(text)["items"] if i["kind"] == "approval"]
    key, version = split_version(item["key"])
    assert key == f"approval:fill:{request['id']}" and version
    assert item["title"] == "On example.com, sign in as me@example.com"
    for secret in ("decision_capability", "application_hash", "revision", "detail"):
        assert secret not in text
    assert request["application_hash"] not in text
