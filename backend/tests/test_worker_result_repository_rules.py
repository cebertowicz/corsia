"""A worker's result on an item nobody is registered to reaches a second agent's own
rule only when that rule names the repository.

Everything between the event and the result runs for real, as
``tests.test_rule_workers_settle`` does: the ``event_rules`` tool, intake and rule
evaluation, the worker runner and the settle. Only the fake ``claude`` and the owner's
own turn after a wake are recorded.
"""

from __future__ import annotations

import json
import uuid

import pytest

from tests.rule_worker_helpers import (  # noqa: F401 - ``world`` is this file's fixture
    OWNER, atool, fenced, make_rule, request, run_scripts, settle_all, worker_events, world,
)

REPO = "o/r"
ITEM = f"{REPO}#7"
SECOND = "rw-second"
OTHER_AGENT = "rw-other-agent"


def _rows(rule_id: str) -> list[tuple]:
    """What one rule decided for the worker's event: ``(outcome, thread, reason)``."""
    from infra.database import get_db

    return [tuple(row) for row in get_db().execute(
        "SELECT outcome, thread_id, reason FROM event_route_decisions "
        "WHERE rule_id=? ORDER BY id", (rule_id,)).fetchall()]


def _agent(project_id: str, thread_id: str) -> str:
    from tests.event_routing_helpers import mk_thread

    return mk_thread(thread_id, project_id=project_id)


def _other_project() -> tuple[str, str]:
    """A project of its own and one agent in it."""
    from infra.database import get_db
    from tests.project_ref_helpers import project_ref

    slug = f"rw-other-{uuid.uuid4().hex[:8]}"
    project = f"project-{slug}"
    db = get_db()
    db.execute("INSERT INTO projects (id, name, path, created_at, updated_at) VALUES (?,?,?,'t','t')",
               (project, slug, project_ref(slug)))
    db.commit()
    return project, _agent(project, OTHER_AGENT)


async def _rule(writer: str, *, event_type: str, action: str, match: list, **kwargs) -> str:
    """One rule of ``writer``'s on a worker event; its id, or the test fails on its refusal."""
    created = await atool(writer, operation="create", connector="worker", event_type=event_type,
                          action=action, match=match, **kwargs)
    assert isinstance(created, dict), created
    return created["id"]


def _agent_script(world, monkeypatch, thread: str, name: str) -> str:
    """One of ``thread``'s script schedules, whose run only records its stdin."""
    from automation import script_runner, script_schedules
    from automation.script_sandbox import ScriptRun
    from infra.database import get_db

    world.setdefault("script_inputs", [])

    async def fake(thread_id, project_id, path, *, run_id, timeout_seconds, stdin=None,
                   trace=(), rule_id=None, github_repo=None):
        world["script_inputs"].append(json.loads(stdin) if stdin is not None else None)
        return ScriptRun(0, b"", b"", False)

    monkeypatch.setattr(script_runner, "run_script", fake)
    folder = world["root"] / ".threads" / thread
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(f"# {name}\n")
    return script_schedules.create_script(
        thread, world["project"], script_path=path, script_sha256=script_schedules.file_sha256(path),
        cadence_seconds=None, series=[], timeout_seconds=30, now="2026-01-01T00:00:00+00:00",
        db=get_db(),
    ).id


async def _worker_returns_on_an_unowned_pr(world, *, kind: str = "result") -> None:
    """A worker the rule owner's own ``start_worker`` rule started, returning on a pull
    request nobody is registered to: routing gives its event no thread."""
    from infra.database import write_transaction

    world["reply"].write_text(fenced({"findings": []}) if kind == "result" else "no json here")
    rule = await make_rule()
    await request()
    with write_transaction(None, scope="test_unowned_worker_result") as db:
        db.execute("UPDATE event_route_decisions SET artifact_integration='github', "
                   "artifact_type='pull-request', artifact_external_id=? WHERE rule_id=?",
                   (ITEM, rule))
    await settle_all()
    # The event was admitted, so a rule with no row was passed over, not left untried.
    assert [name for name, _ in worker_events()] == [f"worker.{kind}"]


# A -- a second agent in the project, whose own rule names the repository.
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["result", "no_result"])
@pytest.mark.parametrize("action", ["deliver", "run_script"])
async def test_a_second_agents_rule_naming_the_repository_fires(world, monkeypatch, kind, action):
    second = _agent(world["project"], SECOND)
    event_type = kind
    naming = [{"field": "repo", "op": "eq", "value": REPO}]
    if action == "run_script":
        script = _agent_script(world, monkeypatch, second, "watch.sh")
        rule = await _rule(second, event_type=event_type, action=action, match=naming, script_id=script)
    else:
        rule = await _rule(second, event_type=event_type, action=action, match=naming)
    await _worker_returns_on_an_unowned_pr(world, kind=kind)
    (outcome, thread, _reason), = _rows(rule)
    assert thread == second
    if action == "run_script":
        assert outcome == "queued"
        await run_scripts()
        assert [event["type"] for event in world["script_inputs"]] == [f"worker.{kind}"]
        assert world["script_inputs"][0]["facts"]["repo"] == REPO
    else:
        assert outcome in ("woke", "digested")


# B -- the same second agent, whose rule to itself names no repository.
@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["deliver", "run_script"])
async def test_a_second_agents_rule_that_names_no_repository_does_not_fire(world, monkeypatch, action):
    second = _agent(world["project"], SECOND)
    naming = [{"field": "requester", "op": "present"}]
    if action == "run_script":
        script = _agent_script(world, monkeypatch, second, "watch.sh")
        rule = await _rule(second, event_type="result", action=action,
                           match=naming, script_id=script)
    else:
        rule = await _rule(second, event_type="result", action=action, match=naming)
    await _worker_returns_on_an_unowned_pr(world)
    assert _rows(rule) == []


# C -- the same second agent, whose rule names another repository.
@pytest.mark.asyncio
async def test_a_second_agents_rule_naming_another_repository_does_not_fire(world):
    second = _agent(world["project"], SECOND)
    rule = await _rule(second, event_type="result", action="deliver",
                       match=[{"field": "repo", "op": "eq", "value": "elsewhere/r"}])
    await _worker_returns_on_an_unowned_pr(world)
    assert _rows(rule) == []


# D -- a rule naming the repository, written by an agent in a project of its own.
@pytest.mark.asyncio
async def test_a_rule_naming_the_repository_from_another_project_does_not_fire(world):
    _project, other = _other_project()
    rule = await _rule(other, event_type="result", action="deliver",
                       match=[{"field": "repo", "op": "eq", "value": REPO}])
    await _worker_returns_on_an_unowned_pr(world)
    assert _rows(rule) == []


# E -- the requester's own rule to itself still fires, and names nothing.
@pytest.mark.asyncio
async def test_the_requesters_own_rule_to_itself_still_fires(world):
    rule = await _rule(OWNER, event_type="result", action="deliver",
                       match=[{"field": "requester", "op": "present"}])
    await _worker_returns_on_an_unowned_pr(world)
    (outcome, thread, _reason), = _rows(rule)
    assert thread == OWNER and outcome in ("woke", "digested")


# F -- another writer's start_worker rule naming the repository queues no start.
@pytest.mark.asyncio
async def test_another_agents_start_worker_rule_naming_the_repository_does_not_fire(world):
    second = _agent(world["project"], SECOND)
    rule = await _rule(second, event_type="result", action="start_worker",
                       match=[{"field": "repo", "op": "eq", "value": REPO}],
                       workflow_id="worker-flow", request_identity_fact="item")
    await _worker_returns_on_an_unowned_pr(world)
    assert _rows(rule) == []


# G -- the repository a rule names compares without regard to case.
@pytest.mark.asyncio
async def test_the_repository_a_rule_names_compares_without_regard_to_case(world):
    second = _agent(world["project"], SECOND)
    rule = await _rule(second, event_type="result", action="deliver",
                       match=[{"field": "repo", "op": "eq", "value": REPO.upper()}])
    await _worker_returns_on_an_unowned_pr(world)
    (outcome, thread, _reason), = _rows(rule)
    assert thread == second and outcome in ("woke", "digested")