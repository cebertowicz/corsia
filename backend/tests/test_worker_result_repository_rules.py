"""A worker's result on an item nobody is registered to reaches a second agent only
through a rule of its own that runs its script and names the repository, in the scope
the worker was started in.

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
    OWNER, atool, fenced, make_rule, request, run_scripts, settle_all, starts, worker_events,
    world,
)

REPO = "o/r"
ITEM = f"{REPO}#7"
SECOND = "rw-second"
OTHER_AGENT = "rw-other-agent"
LEAD = "rw-lead"
NAMING = [{"field": "repo", "op": "eq", "value": REPO}]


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


def _agent_script(world, monkeypatch, thread: str, name: str, project: str | None = None) -> str:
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
        thread, project or world["project"], script_path=path,
        script_sha256=script_schedules.file_sha256(path),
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


# A -- a second agent in the project, whose own script rule names the repository.
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["result", "no_result"])
async def test_a_second_agents_script_rule_naming_the_repository_fires(world, monkeypatch, kind):
    second = _agent(world["project"], SECOND)
    script = _agent_script(world, monkeypatch, second, "watch.sh")
    rule = await _rule(second, event_type=kind, action="run_script", match=NAMING, script_id=script)
    await _worker_returns_on_an_unowned_pr(world, kind=kind)
    assert _rows(rule) == [("queued", second, None)]
    await run_scripts()
    assert [event["type"] for event in world["script_inputs"]] == [f"worker.{kind}"]
    assert world["script_inputs"][0]["facts"]["repo"] == REPO


# A2 -- no deliver rule of another agent's fires, so the event wakes nobody new: its own
# to itself, as a wake or a digest, or its project's lead's digest for a third agent.
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["wake", "digest"])
async def test_a_second_agents_deliver_rule_naming_the_repository_does_not_fire(world, mode):
    second = _agent(world["project"], SECOND)
    rule = await _rule(second, event_type="result", action="deliver", match=NAMING, mode=mode)
    await _worker_returns_on_an_unowned_pr(world)
    assert _rows(rule) == []


@pytest.mark.asyncio
async def test_a_leads_digest_for_another_agent_naming_the_repository_does_not_fire(world):
    from infra.database import write_transaction

    second, lead = _agent(world["project"], SECOND), _agent(world["project"], LEAD)
    with write_transaction(None, scope="test_project_lead") as db:
        db.execute("UPDATE projects SET conductor_thread_id=? WHERE id=?", (lead, world["project"]))
    rule = await _rule(lead, event_type="result", action="deliver", match=NAMING,
                       to=f"thread:{second}", mode="digest")
    await _worker_returns_on_an_unowned_pr(world)
    assert _rows(rule) == []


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


# C -- the same second agent, whose script rule names another repository.
@pytest.mark.asyncio
async def test_a_second_agents_rule_naming_another_repository_does_not_fire(world, monkeypatch):
    second = _agent(world["project"], SECOND)
    script = _agent_script(world, monkeypatch, second, "watch.sh")
    rule = await _rule(second, event_type="result", action="run_script", script_id=script,
                       match=[{"field": "repo", "op": "eq", "value": "elsewhere/r"}])
    await _worker_returns_on_an_unowned_pr(world)
    assert _rows(rule) == []


# D -- a script rule naming the repository, written by an agent in a project of its own.
@pytest.mark.asyncio
async def test_a_rule_naming_the_repository_from_another_project_does_not_fire(world, monkeypatch):
    project, other = _other_project()
    script = _agent_script(world, monkeypatch, other, "watch.sh", project)
    rule = await _rule(other, event_type="result", action="run_script", match=NAMING, script_id=script)
    await _worker_returns_on_an_unowned_pr(world)
    assert _rows(rule) == []


# D2 -- the requester moves into that project before its start has settled: the lookup now
# reads the project it moved to, and the result still belongs to the one it left. Moved
# while its worker is out, the worker returns; moved while the start is still queued, the
# start is refused from the project it moved to and settles with no result.
@pytest.mark.asyncio
@pytest.mark.parametrize("worker_out, kind", [(True, "result"), (False, "no_result")])
async def test_a_result_does_not_follow_its_requester_into_another_project(
        world, monkeypatch, worker_out, kind):
    from api.thread_mutations import _write_project_patch
    from automation import worker_runner
    from infra.database import write_transaction

    project, other = _other_project()
    script = _agent_script(world, monkeypatch, other, "watch.sh", project)
    watching = [await _rule(other, event_type=each, action="run_script", match=NAMING, script_id=script)
                for each in ("result", "no_result")]
    world["reply"].write_text(fenced({"findings": []}))
    start = await make_rule()
    await request()
    with write_transaction(None, scope="test_unowned_item") as db:
        db.execute("UPDATE event_route_decisions SET artifact_integration='github', "
                   "artifact_type='pull-request', artifact_external_id=? WHERE rule_id=?",
                   (ITEM, start))
    if worker_out:
        # A start claimed in a pass is not settled in that pass, so its worker is out here.
        assert await worker_runner.drive() == 1
    (_outcome, _reason, _identity, worker), = starts(start)
    assert (worker is not None) is worker_out
    with write_transaction(None, scope="test_requester_moves") as db:
        _write_project_patch(db, OWNER, project, world["project"], "2026-01-01T00:00:00+00:00")
    await settle_all()
    assert [name for name, _ in worker_events()] == [f"worker.{kind}"]
    assert [_rows(rule) for rule in watching] == [[], []]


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


# G -- a worker rule's test on the repository still compares exactly: the requester's own
# rule in another case does not fire, and its not_eq in another case does.
@pytest.mark.asyncio
async def test_a_worker_rules_repository_test_still_compares_exactly(world):
    other_case = REPO.upper()
    same = await _rule(OWNER, event_type="result", action="deliver",
                       match=[{"field": "repo", "op": "eq", "value": other_case}])
    differs = await _rule(OWNER, event_type="result", action="deliver",
                          match=[{"field": "repo", "op": "not_eq", "value": other_case}])
    await _worker_returns_on_an_unowned_pr(world)
    assert _rows(same) == []
    (outcome, thread, _reason), = _rows(differs)
    assert thread == OWNER and outcome in ("woke", "digested")