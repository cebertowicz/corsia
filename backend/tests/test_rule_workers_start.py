"""``start_worker`` rules start one confined worker per request (R19, R24, design §4.2, §8.1).

Through the real tool, intake, evaluation, runner, spawn and Claude Code runtime; only the
``claude`` binary is a fake that answers with the test's reply.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.rule_worker_helpers import (  # noqa: F401
    OWNER, atool, make_rule, owner_wakes, request, settle_all, starts, world, worker_events,
)


def _launch(worker: str) -> dict:
    from infra.database import get_db

    row = get_db().execute(
        "SELECT i.metadata FROM artifact_identities i JOIN artifact_registrations r "
        "ON r.artifact_id=i.id WHERE r.parent_thread_id=? AND i.integration='claude-code' "
        "AND i.type='session'", (worker,)).fetchone()
    return json.loads(row["metadata"])["claude_invocation"]


def _decision(rule: str) -> int:
    from infra.database import get_db

    return get_db().execute("SELECT id FROM event_route_decisions WHERE rule_id=? ORDER BY id",
                            (rule,)).fetchone()[0]


def _workers() -> list[str]:
    from infra.database import get_db

    return [row[0] for row in get_db().execute("SELECT id FROM threads WHERE spawned_by=?", (OWNER,))]


# 1 -- a matching rule starts one worker with the review profile, reading only its inputs.
@pytest.mark.asyncio
async def test_a_matching_rule_starts_one_review_worker_that_reads_only_its_inputs(world):
    from automation import worker_runner
    from infra.database import get_db

    rule = await make_rule()
    await request()
    assert starts(rule) == [("queued", None, "pr-1@a1", None)]

    assert await worker_runner.drive() == 1
    [(outcome, _reason, identity, worker)] = starts(rule)
    assert outcome == "started" and identity == "pr-1@a1" and _workers() == [worker]
    child = get_db().execute("SELECT spawned_by, model FROM threads WHERE id=?", (worker,)).fetchone()
    assert (child["spawned_by"], child["model"]) == (OWNER, "claude-code/sonnet")
    assert get_db().execute("SELECT title FROM threads WHERE id=?", (worker,)).fetchone()[0] == "worker-flow"
    launch = _launch(worker)
    start_dir = world["folder"] / "workers" / str(_decision(rule))
    assert launch["confinement"] == "untrusted"
    from infra.thread_confinement import read_dirs
    assert read_dirs(worker, get_db()) == (str(world["staging"].resolve()), str(start_dir))

    await settle_all()
    assert starts(rule)[0][0] == "returned"
    assert [kind for kind, _ in worker_events()] == ["worker.result"]
    assert start_dir.is_dir() and not any(start_dir.iterdir())


@pytest.mark.asyncio
async def test_settled_worker_cold_launch_keeps_its_start_readable(world):
    from automation import worker_runner
    from infra.database import get_db
    from subagents.cc_confinement import launch_confinement
    from subagents.cc_startup_context import _launch_confinement

    rule = await make_rule()
    await request()
    assert await worker_runner.drive() == 1
    worker = starts(rule)[0][3]
    await settle_all()
    assert starts(rule)[0][0] == "returned"
    confinement = launch_confinement(worker, None, get_db())
    assert _launch_confinement(confinement, confinement.working_dir, worker) == "untrusted"


@pytest.mark.asyncio
async def test_startup_repairs_old_missing_start_path_for_cold_launch(world):
    from automation import worker_runner
    from automation.worker_start_repair import repair_worker_start_dirs
    from infra.database import get_db
    from infra.thread_confinement import record
    from subagents.cc_confinement import ConfinementRefused, launch_confinement
    from subagents.cc_startup_context import _launch_confinement

    rule = await make_rule()
    await request()
    assert await worker_runner.drive() == 1
    worker = starts(rule)[0][3]
    await settle_all()
    start = world["folder"] / "workers" / str(_decision(rule))
    start.rmdir()  # The old settlement removed this path.
    db = get_db()
    confinement = launch_confinement(worker, None, db)
    with pytest.raises(ConfinementRefused):
        _launch_confinement(confinement, confinement.working_dir, worker)

    other = world["folder"] / "other" / "2"
    nondigit = start.parent / "not-a-number"
    nested = start.parent / "3" / "4"
    missing_parent = world["folder"] / "missing" / "workers" / "5"
    db.execute("INSERT INTO threads (id, user_id, spawned_by, created_at, updated_at) "
               "VALUES ('repair-shapes', 'user-1', ?, 't', 't')", (OWNER,))
    record(db, "repair-shapes", "untrusted", tuple(map(str, (other, nondigit, nested, missing_parent))))
    purged = start.parent / "987654"
    db.execute("INSERT INTO threads (id, user_id, spawned_by, lifecycle_state, created_at, updated_at) "
               "VALUES ('repair-purged', 'user-1', ?, 'purged', 't', 't')", (OWNER,))
    record(db, "repair-purged", "untrusted", (str(purged),))
    db.commit()
    db.close()
    repair_worker_start_dirs()
    repair_worker_start_dirs()  # Idempotent.
    assert start.is_dir() and not any(start.iterdir())
    assert not any(path.exists() for path in (other, nondigit, nested, missing_parent, purged))
    db = get_db()
    try:
        confinement = launch_confinement(worker, None, db)
        assert _launch_confinement(confinement, confinement.working_dir, worker) == "untrusted"
    finally:
        db.close()


# 2 -- a repeated request starts nothing, while queued and after its result returned.
@pytest.mark.asyncio
async def test_a_repeated_request_starts_nothing(world):
    rule = await make_rule()
    await request()
    await request()
    await settle_all()
    await request()
    await settle_all()
    assert [row[:2] for row in starts(rule)] == [
        ("returned", None), ("skipped", "duplicate request"), ("skipped", "duplicate request")]
    assert len(_workers()) == 1


# 8 -- a staging path outside the owner's staging folder refuses the start and tells the owner.
@pytest.mark.asyncio
async def test_a_staging_path_outside_the_folder_is_refused_and_the_owner_told(world):
    rule = await make_rule()
    await request(staging_path="../../..")
    await settle_all()
    [(outcome, reason, _identity, worker)] = starts(rule)
    assert outcome == "refused" and worker is None
    assert reason.startswith("staging_path ../../.. is outside your staging folder")
    assert _workers() == [] and [kind for kind, _ in worker_events()] == ["worker.no_result"]
    [wake] = owner_wakes()
    assert "couldn’t start worker-flow: staging_path ../../.. is outside your staging folder" in wake
    # The refusal released the identity: the same request with a good path starts.
    await request()
    await settle_all()
    assert [row[0] for row in starts(rule)] == ["refused", "returned"]


# 1 (read paths) -- a worker reads its staging directory and its start's empty directory, and its
# working directory is neither of them, an ancestor of either, or inside either.
@pytest.mark.asyncio
async def test_the_worker_reads_only_its_staging_and_start_directories_and_never_runs_in_them(world):
    from automation import worker_runner
    from infra.database import get_db
    from infra.thread_confinement import read_dirs

    world["reply"].write_text("HANG")
    rule = await make_rule()
    await request()
    assert await worker_runner.drive() == 1
    [(outcome, _reason, _identity, worker)] = starts(rule)
    assert outcome == "started"
    staging = world["staging"].resolve()
    start = world["folder"] / "workers" / str(_decision(rule))
    assert read_dirs(worker, get_db()) == (str(staging), str(start))
    assert start.is_dir() and list(start.iterdir()) == []
    cwd = Path(_launch(worker)["working_dir"])
    assert cwd.name == "confined" and cwd.is_dir()
    for read in (staging, start):
        assert cwd != read and cwd not in read.parents and read not in cwd.parents


# 10 -- a paused owner's start is skipped, not replayed; a fresh request after resume starts.
@pytest.mark.asyncio
async def test_a_paused_owner_skips_and_a_request_after_resume_starts(world, monkeypatch):
    paused = {"on": True}
    monkeypatch.setattr("plans.public.thread_paused_since",
                        lambda _db, thread: "2026-01-01" if paused["on"] and thread == OWNER else None)
    rule = await make_rule()
    await request()
    await settle_all()
    assert starts(rule) == [("skipped", "owner paused", "pr-1@a1", None)]
    paused["on"] = False
    await settle_all()
    assert [row[0] for row in starts(rule)] == ["skipped"]  # no replay
    await request()
    await settle_all()
    assert [row[0] for row in starts(rule)] == ["skipped", "returned"]
    assert len(_workers()) == 1


# 12 -- a Local only owner's start runs local or is refused: test_rule_workers_local_only.

def _select_codex_owner():
    from infra.database import get_db, write_transaction

    other = get_db().execute("SELECT id FROM models WHERE harness='codex' AND available=1 ORDER BY id LIMIT 1").fetchone()
    with write_transaction(None, scope="rule_worker_model") as db:
        db.execute("UPDATE threads SET model=? WHERE id=?", (other[0], OWNER))
    return other[0]


# Codex owners pass the same preparation contract; launch enforces confinement.
@pytest.mark.asyncio
async def test_codex_owner_prepares_a_confined_worker(world):
    from automation import worker_runner
    from infra.db_async import run_in_db

    def prepare():
        model = _select_codex_owner()
        found = worker_runner._prepare(
            {"thread_id": OWNER, "workflow_id": "worker-flow"},
            {"event": {"facts": {"staging_path": "req"}}},
        )
        assert found["model"] == model
        assert found["staging"] == str(world["staging"].resolve())
        assert found["schema"]

    await run_in_db(prepare)
    assert _workers() == []


@pytest.mark.asyncio
async def test_unverified_codex_owner_is_told_before_a_worker_exists(world, monkeypatch):
    from automation import worker_runner
    from infra.db_async import run_in_db
    from subagents import codex_confinement
    from subagents.cc_confinement import ConfinementRefused
    from unittest.mock import AsyncMock

    await run_in_db(_select_codex_owner)
    monkeypatch.setattr(codex_confinement, "verify_version", AsyncMock(side_effect=ConfinementRefused("version refused")))
    rule = await make_rule()
    await request()
    assert await worker_runner.drive() == 0
    assert starts(rule)[0][0] == "refused"
    assert _workers() == []
    assert "version refused" in owner_wakes()[0]


@pytest.mark.asyncio
async def test_verified_codex_owner_reaches_spawn(world, monkeypatch):
    from infra.db_async import run_in_db
    from subagents import codex_confinement
    from tools import delegate_task
    from unittest.mock import AsyncMock

    await run_in_db(_select_codex_owner)
    probe = AsyncMock()
    spawn = AsyncMock(return_value={"thread_id": "worker"})
    monkeypatch.setattr(codex_confinement, "verify_version", probe)
    monkeypatch.setattr(delegate_task, "_spawn", spawn)
    rule = await make_rule()
    await request()
    from automation import worker_runner
    assert await worker_runner.drive() == 1
    probe.assert_awaited_once()
    assert spawn.await_args.args[3]["confinement"] == "untrusted"


# 13 -- worker.* is CORSIA's alone: an agent's emit and a script or CLI line are refused.
@pytest.mark.asyncio
async def test_worker_events_from_anyone_but_corsia_are_refused(world):
    from events.intake import admit_event

    emitted = await atool(OWNER, operation="emit", event_type="worker.result",
                          facts={"run_id": "1", "result": "{}"})
    assert isinstance(emitted, str) and "reserved_type" in emitted
    for origin in ("emitter", "connector"):
        admitted = await admit_event(event_type="worker.no_result", facts={"run_id": "2"},
                                     origin=origin, producer="script:x", event_id=f"spoof-{origin}")
        assert admitted.refusal is not None and admitted.refusal.code == "reserved_type"
    assert worker_events() == []


# 14 -- create refuses a workflow with no result, one the writer can't read, and other actions' fields.
@pytest.mark.asyncio
@pytest.mark.parametrize(("extra", "said"), [
    ({"workflow_id": "nope"}, "nope isn't a workflow you can read"),
    ({"to": "self"}, "A start_worker rule takes no to"),
    ({"mode": "wake"}, "A start_worker rule takes no mode"),
    ({"note": "hi"}, "A start_worker rule takes no note"),
    ({"script_id": "s1"}, "A start_worker rule takes no script_id"),
    ({"request_identity_fact": "colour"}, "request_identity_fact names the"),
])
async def test_create_refuses_what_a_start_worker_rule_cannot_take(world, extra, said):
    args = {"workflow_id": "worker-flow", "request_identity_fact": "request", **extra}
    refused = await atool(OWNER, operation="create", connector="qa", event_type="request",
                          action="start_worker", match=[{"field": "request", "op": "present"}], **args)
    assert isinstance(refused, str) and said in refused


@pytest.mark.asyncio
async def test_create_refuses_a_workflow_that_declares_no_result(world):
    sidecar = world["root"] / "skills" / "worker-flow" / "corsia.yaml"
    sidecar.write_text("handler: {kind: instruction}\nworkflow:\n  steps:\n"
                       "    - {id: read, title: Read it, required: true, check: read}\n")
    refused = await atool(OWNER, operation="create", connector="qa", event_type="request",
                          action="start_worker", workflow_id="worker-flow", request_identity_fact="request",
                          match=[{"field": "request", "op": "present"}])
    assert isinstance(refused, str) and "declares no result" in refused
