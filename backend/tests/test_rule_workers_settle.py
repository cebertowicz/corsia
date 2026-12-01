"""A rule-started worker settles once, as one ``worker.result`` or ``worker.no_result`` (R24, §4.2).

Through the real runtime with a fake ``claude``; a worker is killed for real, and the
owner's ``run_script`` rules run through the real script runner with only the sandboxed
process recorded.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest

from tests.rule_worker_helpers import (  # noqa: F401
    OWNER, atool, fenced, make_rule, owner_script, owner_wakes, request, run_scripts, settle_all,
    starts, world, worker_events,
)


async def _script_rule(script_id: str, kind: str) -> str:
    created = await atool(OWNER, operation="create", connector="worker", event_type=kind,
                          action="run_script", script_id=script_id,
                          match=[{"field": "requester", "op": "present"}])
    assert isinstance(created, dict), created
    return created["id"]


@pytest.mark.asyncio
async def test_unreachable_intake_keeps_worker_result_for_next_pass(world, monkeypatch):
    import sqlite3
    from automation import worker_runner
    from events import intake

    rule = await make_rule()
    await request()
    real, attempts = intake.admit_event, []

    async def unavailable(**kwargs):
        if kwargs["event_type"] == "worker.result":
            attempts.append(kwargs["event_id"])
            raise sqlite3.OperationalError("database is locked")
        return await real(**kwargs)

    monkeypatch.setattr(intake, "admit_event", unavailable)
    for _ in range(300):
        try:
            await worker_runner.drive()
        except sqlite3.OperationalError:
            break
        await asyncio.sleep(0.02)
    assert attempts and starts(rule)[0][0] == "started" and not worker_events()
    recovered = []

    async def capture(**kwargs):
        recovered.append(kwargs)
        return await real(**kwargs)

    monkeypatch.setattr(intake, "admit_event", capture)
    await settle_all()
    assert starts(rule)[0][0] == "returned"
    assert worker_events() == [("worker.result", attempts[0])]
    assert json.loads(recovered[0]["facts"]["result"])["findings"][0]["title"] == "Off by one"


@pytest.mark.asyncio
@pytest.mark.parametrize('generic_report', [False, True])
async def test_failed_admission_offers_rule_worker_once_with_classified_reason(world, monkeypatch, generic_report):
    from automation import worker_runner
    from events import worker_starts
    from infra.database import write_transaction
    from infra.failed_child_admission import drive_failed_child, record_failed_child

    rule = await make_rule()
    await request()
    with write_transaction(None, scope="rule_worker_failed_admission") as db:
        decision = db.execute("SELECT id FROM event_route_decisions WHERE rule_id=?", (rule,)).fetchone()[0]
        worker_starts.claim(db, decision)
        db.execute("INSERT INTO threads (id,user_id,model,project_id,spawned_by,created_at,updated_at) "
                   "VALUES ('failed-worker','user-1','claude-code/sonnet',?,?,'t','t')", (world['project'], OWNER))
        worker_starts.made(db, decision, 'failed-worker', '{}')
        db.execute("INSERT INTO active_turns (id,thread_id,status,started_at,ended_at,boot_epoch,execution_epoch,model,error) "
                   "VALUES ('failed-turn','failed-worker','error','t','t','boot',0,'claude-code/sonnet','private failure details')")
    if generic_report:
        from events.delivery import enqueue_event_wake
        from infra.input_sequencing import sequence_attempt

        enqueue_event_wake('failed-worker', 'system.restart.recovery', 'recover', message_id='failed-wake')
        with write_transaction(None, scope='rule_worker_failed_wake') as db:
            db.execute("UPDATE messages SET active_turn_id='failed-turn' WHERE thread_id='failed-worker' AND delivery_state='queued'")
            rows = db.execute("SELECT * FROM messages WHERE thread_id='failed-worker' AND delivery_state='queued' ORDER BY input_order").fetchall()
            sequence_attempt(db, rows, state='failed', outcome='proved_no_write', error='private failure details')
    pokes = []
    monkeypatch.setattr(worker_runner, 'poke', lambda **kwargs: pokes.append(kwargs))
    with write_transaction(None, scope='failed_child_notice_test') as db:
        notice = record_failed_child(db, 'failed-worker', 'private failure details', turn_id='failed-turn')
    await drive_failed_child(notice)
    assert pokes == [{}]
    await worker_runner.drive()
    await worker_runner.drive()
    from infra.database import get_db

    assert starts(rule)[0][:2] == ('no_result', "the agent's turn failed"), [tuple(row) for row in get_db().execute("SELECT id,delivery_state FROM messages WHERE thread_id='failed-worker'")]
    assert [kind for kind, _ in worker_events()] == ['worker.no_result']
    if generic_report:
        from infra.database import get_db

        reports = get_db().execute("SELECT id FROM messages WHERE thread_id=? AND id LIKE 'wake-failed:failed-wake:%'", (OWNER,)).fetchall()
        assert len(reports) == 1 and owner_wakes() == []
    else:
        assert len(owner_wakes()) == 1 and 'private failure details' not in owner_wakes()[0]


# 3 -- a worker killed mid-run: worker.no_result, the identity released, a re-request starts one.
@pytest.mark.asyncio
async def test_a_killed_worker_returns_no_result_and_releases_its_request(world):
    from automation import worker_runner
    from subagents.cc_runtime_state import _LIVE

    world["reply"].write_text("HANG")
    rule = await make_rule()
    await request()
    assert await worker_runner.drive() == 1
    worker = starts(rule)[0][3]
    for _ in range(200):
        live = _LIVE.get(worker)
        if live is not None and live.session._proc is not None:
            break
        await asyncio.sleep(0.02)
    live.session._proc.kill()
    await settle_all()
    [(outcome, reason, identity, _worker)] = starts(rule)
    assert outcome == "no_result" and reason.startswith("the agent's turn failed") and identity
    assert [kind for kind, _ in worker_events()] == ["worker.no_result"]
    assert len(owner_wakes()) == 1 and world["driven"] == [OWNER]

    world["reply"].write_text(fenced({"findings": []}))
    await request()
    await request()
    await settle_all()
    assert [row[:2] for row in starts(rule)][1:] == [("returned", None), ("skipped", "duplicate request")]


# 3 (restart) -- a start a restart cut short before its worker was made returns no result.
@pytest.mark.asyncio
async def test_a_start_cut_short_by_a_restart_returns_no_result(world):
    from events import worker_starts
    from infra.database import write_transaction

    rule = await make_rule()
    await request()
    with write_transaction(None, scope="rule_worker_claim") as db:
        decision = db.execute("SELECT id FROM event_route_decisions WHERE rule_id=?", (rule,)).fetchone()[0]
        assert worker_starts.claim(db, decision) is not None
    await settle_all()
    assert starts(rule)[0][:2] == ("no_result", "a restart cut the start short")
    assert len(owner_wakes()) == 1


# 3 (restart) -- a worker made but cut short before its first input or turn settles once.
@pytest.mark.asyncio
async def test_a_worker_cut_short_before_its_first_turn_returns_no_result_once(world):
    from events import worker_starts
    from infra.database import write_transaction

    rule = await make_rule()
    await request()
    with write_transaction(None, scope="rule_worker_claim") as db:
        decision = db.execute("SELECT id FROM event_route_decisions WHERE rule_id=?", (rule,)).fetchone()[0]
        assert worker_starts.claim(db, decision) is not None
        worker_starts.made(db, decision, "rw-cut-short", "{}")
    await settle_all()
    await settle_all()
    assert starts(rule) == [("no_result", "a restart cut the start short", "pr-1@a1", "rw-cut-short")]
    assert [kind for kind, _ in worker_events()] == ["worker.no_result"] and len(owner_wakes()) == 1


# 3 (restart) -- a start cut short, made or not, removes its inputs and reports what its row
# kept (the workflow). Its event starts a fresh rule chain even when an older row kept a
# trace, so a rule that retries the review is never skipped as a loop.
@pytest.mark.asyncio
async def test_an_orphaned_start_removes_its_inputs_and_starts_a_fresh_chain(world, monkeypatch):
    from events import intake, worker_starts
    from infra.database import write_transaction

    real, admitted = intake.admit_event, []

    async def recorded(**kwargs):
        admitted.append(kwargs)
        return await real(**kwargs)

    monkeypatch.setattr(intake, "admit_event", recorded)
    rule = await make_rule()
    await request("pr-1@a1")
    await request("pr-2@a1")
    check = json.dumps({"workflow": "worker-flow@3", "trace": ["rule_up", rule]})
    with write_transaction(None, scope="rule_worker_claim") as db:
        unmade, made = (row[0] for row in db.execute(
            "SELECT id FROM event_route_decisions WHERE rule_id=? ORDER BY id", (rule,)))
        for decision in (unmade, made):
            assert worker_starts.claim(db, decision) is not None
        worker_starts.made(db, made, "rw-cut-short", check)
    await settle_all()
    assert [row[:2] for row in starts(rule)] == [("no_result", "a restart cut the start short")] * 2
    assert {(item.get("trace", ()), item["facts"]["workflow"]) for item in admitted
            if item["event_type"] == "worker.no_result"} == {
        ((), "worker-flow"), ((), "worker-flow@3")}


# The owner reads a classified reason; the exception's own text stays in the log.
@pytest.mark.asyncio
async def test_the_owner_wake_and_event_carry_no_exception_text(world, monkeypatch):
    from automation import worker_inputs
    from automation.worker_settle import verdict
    from events import intake
    from infra.database import get_db

    def broken(*_args):
        raise RuntimeError("secret /private/path detail")

    real, admitted = intake.admit_event, []

    async def recorded(**kwargs):
        admitted.append(kwargs["facts"])
        return await real(**kwargs)

    monkeypatch.setattr(worker_inputs, "brief", broken)
    monkeypatch.setattr(intake, "admit_event", recorded)
    rule = await make_rule()
    await request()
    await settle_all()
    [(outcome, reason, *_)] = starts(rule)
    [wake] = owner_wakes()
    stored = [row[0] for row in get_db().execute("SELECT content FROM messages")]
    assert (outcome, reason) == ("refused", "the start failed")
    assert "A rule couldn’t start worker-flow: the start failed\n" in wake
    assert all("secret" not in text and "RuntimeError" not in text
               for text in (reason, *stored, *map(json.dumps, admitted)))
    turn = {"id": "t", "status": "error", "error": "Traceback (most recent call last): secret"}
    assert verdict(turn, None, {}) == ("no_result", {"reason": "the agent's turn failed"})
    assert verdict({**turn, "error": "process_exited"}, None, {})[1] == {
        "reason": "the agent's turn failed (process_exited)"}


# Each settled start is recorded once as a product event: rule, workflow, outcome.
@pytest.mark.asyncio
async def test_each_settled_start_emits_one_product_event(world, monkeypatch):
    from automation import worker_settle

    emitted = []
    monkeypatch.setattr(worker_settle, "emit_product_event",
                        lambda category, action, **kw: emitted.append((category, action, kw)))
    rule = await make_rule()
    await request()
    await settle_all()
    await settle_all()
    [(category, action, kw)] = emitted
    assert (category, action, kw["thread_id"]) == ("event_rule", "start_settled", OWNER)
    props = kw["properties"]
    assert (props["rule_id"], props["outcome"]) == (rule, "returned")
    assert props["workflow"].startswith("worker-flow@") and set(props) == {
        "rule_id", "workflow", "outcome"}


# A worker answers its owner only as a worker.* event while its start is open; once it has
# settled, a later turn (the owner messaged it) is an ordinary child's completion.
@pytest.mark.asyncio
async def test_a_settled_workers_later_turn_wakes_its_owner_as_an_ordinary_child(world, monkeypatch):
    from automation import worker_runner
    from infra.database import get_db, write_transaction
    from infra.queries import insert_message
    from infra.thread_driver import PARENT_COMPLETION_HEADING, _parent_completion

    def completions() -> list[str]:
        return [row[0] for row in get_db().execute(
            "SELECT content FROM messages WHERE thread_id=? AND json_valid(metadata) "
            "AND json_extract(metadata,'$.completion')=1", (OWNER,))]

    def completion(turn_id: str) -> str | None:
        with write_transaction(None, scope="rule_worker_parent_completion") as db:
            return _parent_completion(db, turn_id, worker)

    poke = worker_runner.poke
    monkeypatch.setattr(worker_runner, "poke", lambda **_: None)  # hold the settle back
    rule = await make_rule()
    await request()
    assert await worker_runner.drive() == 1
    worker = starts(rule)[0][3]
    for _ in range(300):
        turn = get_db().execute(
            "SELECT id FROM active_turns WHERE thread_id=? AND status='completed'", (worker,)).fetchone()
        if turn is not None:
            break
        await asyncio.sleep(0.02)
    assert turn is not None, "the worker's turn never completed"
    assert starts(rule)[0][0] == "started"
    assert await asyncio.to_thread(completion, turn[0]) is None and completions() == []

    monkeypatch.setattr(worker_runner, "poke", poke)
    await settle_all()
    assert starts(rule)[0][0] == "returned" and completions() == []

    def start_later_turn() -> None:
        with write_transaction(None, scope="test_later_turn") as db:
            db.execute(
                "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch) "
                "VALUES ('owner-asked',?,0,'claude-code/sonnet','running','2099-01-01','boot')", (worker,),
            )
            insert_message(worker, "assistant", "Answered the owner.", metadata={"turn_id": "owner-asked"}, db=db)

    def finish_later_turn() -> None:
        with write_transaction(None, scope="test_finish_turn") as db:
            db.execute("UPDATE active_turns SET status='completed' WHERE id='owner-asked'")

    await asyncio.to_thread(start_later_turn)
    assert await asyncio.to_thread(completion, "owner-asked") is None and completions() == []
    await asyncio.to_thread(finish_later_turn)
    assert await asyncio.to_thread(completion, "owner-asked") == OWNER
    assert completions() == [
        f"{PARENT_COMPLETION_HEADING}\n\nfrom an untrusted agent; contains outside content\n\nAnswered the owner."
    ]


# 4 -- schema-invalid output: no_result {reason: invalid}; the same request starts nothing, a bumped attempt starts one.
@pytest.mark.asyncio
async def test_an_invalid_result_keeps_its_request_and_a_new_attempt_starts(world, monkeypatch):
    world["reply"].write_text(fenced({"findings": "not a list"}))
    seen = await _script_rule(owner_script(world, monkeypatch, "seen.sh"), "no_result")
    rule = await make_rule()
    await request()
    await settle_all()
    await run_scripts()
    assert starts(rule)[0][:2] == ("invalid", "invalid")
    [facts] = [item["facts"] for item in world["script_inputs"]]
    assert facts["reason"] == "invalid" and facts["valid"] is False and "findings" in facts["detail"]
    assert starts(seen)[0][0] == "ran"

    await request()
    world["reply"].write_text(fenced({"findings": []}))
    await request("pr-1@a2")
    await settle_all()
    assert [row[:3] for row in starts(rule)] == [
        ("invalid", "invalid", "pr-1@a1"), ("skipped", "duplicate request", None),
        ("returned", None, "pr-1@a2")]


# 5 -- a fenced, text-wrapped payload is accepted with its defaults and coercions applied.
@pytest.mark.asyncio
async def test_a_wrapped_payload_is_accepted_with_defaults_and_coercions(world, monkeypatch):
    world["reply"].write_text(fenced({"findings": [
        {"title": "Off by one", "severity": "weird", "line": "7"},
        {"title": "Typo", "severity": "minor", "blocking": True},
    ]}))
    got = await _script_rule(owner_script(world, monkeypatch, "got.sh"), "result")
    rule = await make_rule()
    await request()
    await settle_all()
    await run_scripts()
    assert starts(rule)[0][0] == "returned" and starts(got)[0][0] == "ran"
    [event] = world["script_inputs"]
    facts = event["facts"]
    assert event["type"] == "worker.result" and facts["valid"] is True
    assert json.loads(facts["result"]) == {"findings": [
        {"title": "Off by one", "severity": "nit", "line": 7, "blocking": False},
        {"title": "Typo", "severity": "minor", "blocking": True},
    ]}
    assert facts["workflow"].startswith("worker-flow@") and facts["request_identity"] == "pr-1@a1"
    assert facts["source"] == "qa.request" and facts["requester"] == OWNER
    assert owner_wakes() == []  # a result is never a wake for the rule owner


# 7 -- nothing usable came back: an owner whose run_script took worker.no_result gets no wake.
@pytest.mark.asyncio
async def test_an_owner_whose_script_took_no_result_is_not_woken(world, monkeypatch):
    world["reply"].write_text("no json here")
    await _script_rule(owner_script(world, monkeypatch, "took.sh"), "no_result")
    rule = await make_rule()
    await request()
    await settle_all()
    await run_scripts()
    assert starts(rule)[0][:2] == ("invalid", "invalid")
    assert len(world["script_inputs"]) == 1
    assert owner_wakes() == [] and world["driven"] == []


@pytest.mark.asyncio
async def test_an_owner_without_such_a_script_is_woken_once(world):
    world["reply"].write_text("no json here")
    rule = await make_rule()
    await request()
    await settle_all()
    await settle_all()
    assert starts(rule)[0][:2] == ("invalid", "invalid")
    [wake] = owner_wakes()
    assert "worker-flow" in wake and "invalid" in wake and world["driven"] == [OWNER]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["result", "no_result"])
async def test_script_consumes_worker_event_on_unowned_artifact(world, monkeypatch, kind):
    from infra.database import get_db
    from infra.database import write_transaction

    world["reply"].write_text(fenced({"findings": []}) if kind == "result" else "no json here")
    await _script_rule(owner_script(world, monkeypatch, "consume.sh"), kind)
    rule = await make_rule()
    await request()
    with write_transaction(None, scope="test_unowned_artifact") as db:
        db.execute("UPDATE event_route_decisions SET artifact_integration='github', artifact_type='pull-request', "
                   "artifact_external_id='o/r#7' WHERE rule_id=?", (rule,))
    await settle_all()
    await run_scripts()
    assert len(world["script_inputs"]) == 1
    assert owner_wakes() == [] and world["driven"] == []
    assert get_db().execute("SELECT count(*) FROM dead_letter_events WHERE internal_event=?",
                            (kind,)).fetchone()[0] == 0


async def _result_on_a_prs_artifact(world, monkeypatch, took: bool):
    """A valid result for a PR's start, with the rule owner's own script taking it or not;
    the PR's owner and what reached it, as (thread, facts)."""
    from tests.event_routing_helpers import mk_session, pr_payload, register_pr, route

    repo = "o/r"
    monkeypatch.setattr("events.connectors.github_notifications_feed.tracked_github_repositories",
                        lambda project_id=None: frozenset({repo}) if project_id == world["project"]
                        else frozenset())
    monkeypatch.setattr("events.connectors.github_notifications_feed.projects_tracking_github_repository",
                        lambda repository: frozenset({world["project"]}) if repository == repo
                        else frozenset())
    # A PR webhook carries no staging_path; the worker's one read path is its staging directory.
    monkeypatch.setattr("automation.worker_inputs.staging_dir",
                        lambda _root, _value: str(world["staging"].resolve()))
    pr_owner = mk_session("rw-pr-owner", project_id=world["project"])
    register_pr(repo, 7, pr_owner)
    if took:
        await _script_rule(owner_script(world, monkeypatch, "took.sh"), "result")
    created = await atool(OWNER, operation="create", connector="github", event_type="pr.synchronize",
                          action="start_worker", workflow_id="worker-flow", request_identity_fact="sha",
                          match=[{"field": "sha", "op": "present"}])
    assert isinstance(created, dict), created
    from infra.database import get_db

    # Only the PR's own webhook wake is a live send; it is recorded instead of driven.
    with patch("events.delivery.send_thread_input", AsyncMock()):
        await route("webhook.github.pr_synchronize", pr_payload(repo, 7, action="synchronize"))
        await settle_all()
    assert starts(created["id"])[0][:3] == ("returned", None, "abc123")
    assert [kind for kind, _ in worker_events()] == ["worker.result"]
    delivered = [(row["thread_id"], json.loads(row["content"].split("Details:\n", 1)[1].split("\n\n")[0]))
                 for row in get_db().execute("SELECT thread_id, content FROM messages "
                                             "WHERE content LIKE '[EVENT: result]%'")]
    if took:
        await run_scripts()
        assert len(world["script_inputs"]) == 1
    return pr_owner, delivered


# 6 -- a valid result on a request's artifact reaches that artifact's owner through rule 0.
@pytest.mark.asyncio
async def test_a_result_on_an_artifact_reaches_its_owner_through_rule_0(world, monkeypatch):
    pr_owner, delivered = await _result_on_a_prs_artifact(world, monkeypatch, took=False)
    assert [thread for thread, _ in delivered] == [pr_owner]
    facts = delivered[0][1]
    assert facts["requester"] == OWNER and facts["item"] == "o/r#7" and facts["valid"] is True


# 6b -- the same result, taken by the rule owner's own run_script: the item's owner is not also sent it.
@pytest.mark.asyncio
async def test_a_result_its_rule_owners_script_took_does_not_reach_the_items_owner(world, monkeypatch):
    _pr_owner, delivered = await _result_on_a_prs_artifact(world, monkeypatch, took=True)
    assert delivered == []


# 6c -- the owner's script on a worker.result for a PR gets that PR's repository as its read
# channel, but only while the project tracks the repository.
@pytest.mark.asyncio
@pytest.mark.parametrize("tracked, expected", [(True, "o/r"), (False, None)])
async def test_a_script_on_a_pr_result_gets_the_prs_repository_channel(world, monkeypatch, tracked, expected):
    from tests.event_routing_helpers import mk_session, pr_payload, register_pr, route

    repo = "o/r"
    monkeypatch.setattr("events.connectors.github_notifications_feed.tracked_github_repositories",
                        lambda project_id=None: frozenset({repo}) if tracked and project_id == world["project"]
                        else frozenset())
    monkeypatch.setattr("events.connectors.github_notifications_feed.projects_tracking_github_repository",
                        lambda repository: frozenset({world["project"]}) if tracked and repository == repo
                        else frozenset())
    monkeypatch.setattr("automation.worker_inputs.staging_dir",
                        lambda _root, _value: str(world["staging"].resolve()))
    register_pr(repo, 7, mk_session("rw-pr-owner", project_id=world["project"]))
    await _script_rule(owner_script(world, monkeypatch, "publish.sh"), "result")
    created = await atool(OWNER, operation="create", connector="github", event_type="pr.synchronize",
                          action="start_worker", workflow_id="worker-flow", request_identity_fact="sha",
                          match=[{"field": "sha", "op": "present"}])
    assert isinstance(created, dict), created
    with patch("events.delivery.send_thread_input", AsyncMock()):
        await route("webhook.github.pr_synchronize", pr_payload(repo, 7, action="synchronize"))
        await settle_all()
    await run_scripts()
    assert [event["type"] for event in world["script_inputs"]] == ["worker.result"]
    assert world["script_repos"] == [expected]


# The settled worker's model is the one its start spawned, from the start's own record.
@pytest.mark.parametrize("outcome, kind", [("returned", "worker.result"), ("no_result", "worker.no_result")])
def test_the_spawned_model_reaches_both_worker_events(outcome, kind):
    from automation import worker_settle

    row = {"id": 1, "thread_id": OWNER, "rule_id": "r", "event_id": "e", "request_identity": "i",
           "connector": "qa", "event_type": "request", "artifact_external_id": "o/r#1",
           "artifact_integration": "github", "artifact_type": "pull_request", "worker_thread_id": None}
    said = {"result": "{}"} if outcome == "returned" else {"reason": "stopped"}
    spawned = {"workflow": "w@1", "settings": {"model": "claude-code/opus[1m]"}}
    item = worker_settle.settlement(row, spawned, outcome, {**said, "model": "forged"})
    assert item.event_type == kind and item.facts["model"] == "claude-code/opus[1m]"
    never_spawned = worker_settle.settlement(row, {"workflow": "w@1"}, outcome, said)
    assert "model" not in never_spawned.facts


# The settled worker's thread rides both events, so a reader can price the run by it.
@pytest.mark.parametrize("outcome, kind", [("returned", "worker.result"), ("no_result", "worker.no_result")])
def test_the_worker_thread_reaches_both_worker_events(outcome, kind):
    from automation import worker_settle
    from events.connectors import get_manifest

    row = {"id": 1, "thread_id": OWNER, "rule_id": "r", "event_id": "e", "request_identity": "i",
           "connector": "qa", "event_type": "request", "artifact_external_id": "o/r#1",
           "artifact_integration": "github", "artifact_type": "pull_request", "worker_thread_id": "w1"}
    said = {"result": "{}"} if outcome == "returned" else {"reason": "stopped"}
    item = worker_settle.settlement(row, {"workflow": "w@1"}, outcome, {**said, "worker_thread": "forged"})
    assert item.event_type == kind and item.facts["worker_thread"] == "w1"
    assert get_manifest("worker").extract_facts({"run_id": "1", **item.facts})["worker_thread"] == "w1"
    refused = worker_settle.settlement({**row, "worker_thread_id": None}, {"workflow": "w@1"}, outcome, said)
    assert "worker_thread" not in refused.facts


@pytest.mark.asyncio
@pytest.mark.parametrize("kind, reply", [("result", fenced({"findings": []})), ("no_result", "no json here")])
async def test_a_settled_workers_event_carries_its_spawned_model_through_the_runtime(world, monkeypatch, kind, reply):
    world["reply"].write_text(reply)
    await _script_rule(owner_script(world, monkeypatch, "model.sh"), kind)
    await make_rule()
    await request()
    await settle_all()
    await run_scripts()
    [event] = world["script_inputs"]
    assert event["type"] == f"worker.{kind}"
    assert event["facts"]["model"] == "claude-code/sonnet"  # the owner's model, as spawned
    from infra.database import get_db

    [worker] = get_db().execute("SELECT worker_thread_id FROM event_route_decisions WHERE id=?",
                                (int(event["facts"]["run_id"]),)).fetchone()
    assert worker and event["facts"]["worker_thread"] == worker


# A start refused after its worker was made (the spawn's later send failed) still names that
# worker and the model it was spawned on; the claimed row predates both.
@pytest.mark.asyncio
async def test_a_start_refused_after_its_worker_was_made_names_that_worker(world, monkeypatch):
    from automation import worker_runner, worker_settle
    from events import intake
    from tools import delegate_task

    real, admitted = intake.admit_event, []

    async def recorded(**kwargs):
        admitted.append(kwargs)
        return await real(**kwargs)

    async def spawn(_parent, _owner, _task, _kwargs, rule_start=None):
        await rule_start("worker-x")
        return "Error: the first input could not be sent"

    monkeypatch.setattr(intake, "admit_event", recorded)
    monkeypatch.setattr(delegate_task, "_spawn", spawn)
    rule = await make_rule()
    await request()
    assert await worker_runner.drive() == 0
    [(outcome, reason, _identity, _worker)] = starts(rule)
    assert (outcome, reason) == ("refused", "the start failed (delegation error)")
    [facts] = [item["facts"] for item in admitted if item["event_type"] == "worker.no_result"]
    assert facts["worker_thread"] == "worker-x" and facts["model"] == "claude-code/sonnet"
    # The owner reads what refused it; the reason stays the fixed text.
    assert facts["detail"] == "Error: the first input could not be sent"
    assert worker_settle.detail("x" * 600) == {"detail": "x" * worker_settle.MAX_DETAIL}
    assert worker_settle.detail(None) == worker_settle.detail("") == {}


# A settled worker's event names its GitHub artifact's repository, so the owner's script on it
# can be given that repository's read channel; any other artifact names none.
@pytest.mark.parametrize("integration, external_id, repo", [
    ("github", "Owner.1/re_po-2#12", "Owner.1/re_po-2"),
    ("github", "o/r#not-a-number", None),
    ("gitlab", "o/r#12", None),
])
def test_a_settled_workers_event_names_its_github_artifacts_repository(integration, external_id, repo):
    from automation import worker_settle

    row = {"id": 1, "thread_id": OWNER, "rule_id": "r", "event_id": "e", "request_identity": "i",
           "connector": "qa", "event_type": "request", "artifact_external_id": external_id,
           "artifact_integration": integration, "artifact_type": "pull_request", "worker_thread_id": None}
    item = worker_settle.settlement(row, {"workflow": "w@1"}, "no_result", {"reason": "stopped", "repo": "x/y"})
    assert item.facts.get("repo") == repo
