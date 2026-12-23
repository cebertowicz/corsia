"""A subagent's parent is the thread that creates it.

A thread can't name another thread, or one of its own workers, as the parent
of a subagent it creates. A visible chat's provenance parent is not a spawner
and is not restricted here.
"""
from __future__ import annotations

import json

import pytest

from delegation_fixtures import _TOKEN, client, deleg_db  # noqa: F401
from tools.registry import ToolRegistry

MODEL = "anthropic/claude-3-5-sonnet"
REFUSAL = (
    "Error creating delegated thread: a subagent's parent is the thread that creates it; "
    "leave parent_thread_id out. To have another agent run a worker, ask that agent."
)
HINT = "\n\n[Analyze the error above and try a different approach.]"


@pytest.fixture
def world(deleg_db, monkeypatch):  # noqa: F811
    """Two agents of one person, a worker under the second, and a record of lineage registrations."""
    deleg_db.executemany(
        "INSERT INTO threads (id,user_id,title,spawned_by,created_at,updated_at) VALUES (?,?,?,?,?,?)",
        [
            ("one", "u-test", "Bookkeeping", None, "t", "t"),
            ("two", "u-test", "Orders", None, "t", "t"),
            ("two-worker", "u-test", "Helper", "two", "t", "t"),
        ],
    )
    deleg_db.commit()
    joined: list[tuple[str, str]] = []

    def record(*, parent_thread_id, thread_id, user_id):
        joined.append((parent_thread_id, thread_id))
        return False

    monkeypatch.setattr("host_access.supervisor.register_host_access_descendant", record)
    return {"db": deleg_db, "joined": joined}


async def _create(caller: str, **params) -> str:
    """Call the tool through the registry, as the thread ``caller``, and return what it reads."""
    from infra import state
    from tools.delegation import DelegateCreateThreadTool

    registry = ToolRegistry()
    registry.register(DelegateCreateThreadTool())
    binding = state._current_thread_id.set(caller)
    try:
        return await registry.execute("delegate_create_thread", {"model": MODEL, **params})
    finally:
        state._current_thread_id.reset(binding)


def _counts(db) -> tuple[int, int]:
    threads = db.execute("SELECT COUNT(*) FROM threads").fetchone()[0]
    return threads, db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("named", ["one", "two-worker", "no-such-thread"])
async def test_a_subagent_under_any_other_thread_is_refused_and_nothing_is_created(world, named):
    before = _counts(world["db"])

    result = await _create("two", thread_kind="subagent", parent_thread_id=named)

    assert result == REFUSAL + HINT
    assert _counts(world["db"]) == before  # no thread row, no spawn chip
    assert world["joined"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [None, "two"])
async def test_a_subagent_of_its_creator_is_created_and_acts_as_its_creator(world, named):
    from infra import credential_scope
    from infra.database import write_transaction

    params = {"thread_kind": "subagent"} | ({"parent_thread_id": named} if named else {})
    created = json.loads(await _create("two", **params))

    assert created["ok"] is True and created["spawned_by"] == "two"
    worker = created["thread_id"]
    row = world["db"].execute("SELECT spawned_by FROM threads WHERE id=?", (worker,)).fetchone()
    assert row["spawned_by"] == "two"
    assert world["joined"] == [("two", worker)]
    chosen = {"everyone": False, "projects": [], "outside": False, "agents": ["two"]}
    with write_transaction(world["db"], scope="test_scope") as conn:
        credential_scope.set_selection(conn, "login", "for-two", chosen, expected_revision=0)
        credential_scope.set_selection(conn, "login", "for-one", {**chosen, "agents": ["one"]}, expected_revision=0)
    assert credential_scope.check(world["db"], "login", "for-two", worker).status == "inside"
    assert credential_scope.check(world["db"], "login", "for-one", worker).status == "outside"


@pytest.mark.asyncio
async def test_a_chat_still_records_the_thread_it_came_from(world):
    created = json.loads(await _create("two", thread_kind="chat", parent_thread_id="one"))

    row = world["db"].execute(
        "SELECT spawned_by, parent_thread_id FROM threads WHERE id=?", (created["thread_id"],),
    ).fetchone()
    assert (row["spawned_by"], row["parent_thread_id"]) == (None, "one")
    assert world["joined"] == []


def _post(client, **body):  # noqa: F811
    return client.post(f"/api/delegation/threads?token={_TOKEN}", json={"model": MODEL, **body})


def test_the_route_refuses_a_subagent_whose_parent_is_not_its_calling_thread(world, client):  # noqa: F811
    before = _counts(world["db"])

    refused = _post(client, thread_kind="subagent", from_thread_id="two", spawned_by="one")

    assert refused.status_code == 403
    assert refused.json()["detail"] == REFUSAL.removeprefix("Error creating delegated thread: ")
    assert _counts(world["db"]) == before
    assert world["joined"] == []


def test_the_route_still_creates_a_subagent_for_its_caller_and_for_the_person(world, client):  # noqa: F811
    own = _post(client, thread_kind="subagent", from_thread_id="two")
    same = _post(client, thread_kind="subagent", from_thread_id="two", spawned_by="two")
    person = _post(client, thread_kind="subagent", spawned_by="one")

    assert [r.status_code for r in (own, same, person)] == [200, 200, 200]
    assert [r.json()["spawned_by"] for r in (own, same, person)] == ["two", "two", "one"]


def test_the_route_still_records_where_a_chat_came_from(world, client):  # noqa: F811
    created = _post(client, thread_kind="chat", from_thread_id="two", spawned_by="one")

    assert created.status_code == 200
    row = world["db"].execute(
        "SELECT spawned_by, parent_thread_id FROM threads WHERE id=?", (created.json()["thread_id"],),
    ).fetchone()
    assert (row["spawned_by"], row["parent_thread_id"]) == (None, "one")
