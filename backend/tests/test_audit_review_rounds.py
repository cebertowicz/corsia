"""The ``review_rounds`` audit metric: how many attempts each gate kind's tasks took.

Every case seeds the plan history the way the plan code writes it -- an acceptance is a
``state_transition`` into an accepted state, a send-back is a ``review_rejected`` whose
revision is linked only by ``revision_created`` -- because the metric reads those events
and nothing else.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from time import monotonic

import pytest

from tests.plan_writer_authorizer import raw_plan_seed

START = "2026-09-20T00:00:00+00:00"
END = "2026-09-21T00:00:00+00:00"
#: The full seven days the audit window allows, the window the scale case measures in.
WEEK = "2026-09-20T00:00:00+00:00"
WEEK_END = "2026-09-27T00:00:00+00:00"
#: A thread's audit id and the person's, as ``PlanActor.audit_id`` writes them.
AGENT = "parent-thread"
PERSON = "user:owner"
CREATED = "2026-09-19T00:00:00+00:00"

_ids = iter(range(100_000))
GATE_PERSON = {"workflow_gate": "acceptance", "workflow_gate_mode": "person"}


@pytest.fixture
def rounds_audit(isolated_db, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with sqlite3.connect(isolated_db) as db:
        db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p1','ProjectOne','t','t')")
        db.executemany(
            "INSERT INTO threads(id,user_id,project_id,title,created_at,updated_at) VALUES (?,?,?,?, 't','t')",
            [("caller", "owner", "p1", "Caller"),
             ("foreign-thread", "foreign-user", "p1", "Foreign")])
        for plan, owner in (("plan", "caller"), ("foreign-plan", "foreign-thread")):
            db.execute("INSERT INTO plans (id,owner_kind,owner_id,state,revision,created_at,updated_at) "
                       "VALUES (?, 'thread', ?, 'active', 1, 't', 't')", (plan, owner))
        db.commit()

    def read(since=START, until=END):
        from api.audit_review_rounds import read_review_rounds
        return audit_reads.read_audit_metric(
            "caller", "owner", "review_rounds", since=since, until=until,
            review_rounds_reader=read_review_rounds)

    return isolated_db, read


def _node(db, node, *, plan="plan", state="accepted", follow_up_of=None, sent_back=0,
          workflow_ref=None, workflow_step=None):
    """One task node, as the plan code writes it. Inside ``seeded``.

    ``sent_back`` is the stored mark a sent-back submission carries (rule R6 of the
    plan-aggregates recount), which the real close writes alongside the state.
    """
    db.execute(
        "INSERT INTO plan_nodes (id,plan_id,parent_id,order_key,kind,title,acceptance_criteria,"
        "state,sent_back,follow_up_of,commitment_id,requirements_revision,revision,workflow_ref,"
        "workflow_step,created_at,updated_at) VALUES (?,?,NULL,1,'task','task','done',?,?,?,?,"
        "1,1,?,?,?,?)",
        (node, plan, state, sent_back, follow_up_of, node, workflow_ref, workflow_step,
         CREATED, CREATED))


def _event(db, node, event, *, prior=None, new=None, actor=None, at=CREATED, payload=None):
    db.execute(
        "INSERT INTO plan_node_events (id,node_id,actor_id,provenance,event,prior_state,new_state,"
        "payload_json,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (f"e{next(_ids)}", node, actor, "test", event, prior, new,
         json.dumps(payload) if payload else None, at))


def _chain(db, name, *, rounds, at, actor=AGENT, reviewer=AGENT, plan="plan", gate=None,
           workflow_ref=None, workflow_step=None):
    """One task and the attempts before it: ``rounds`` attempts, the last one accepted.

    Every attempt but the last is a submission sent back, and the attempt after it is a
    revision linked by ``revision_created`` alone -- the only link the metric follows.
    """
    previous = None
    for attempt in range(rounds):
        node = f"{name}-{attempt}"
        last = attempt == rounds - 1
        _node(db, node, plan=plan, state="accepted" if last else "closed",
              follow_up_of=previous, sent_back=0 if last else 1,
              workflow_ref=workflow_ref, workflow_step=workflow_step)
        _event(db, node, "node_created", actor=reviewer, payload=gate)
        if attempt:
            _event(db, node, "revision_created", actor=reviewer, at=at,
                   payload={"source_node_id": previous})
        if last:
            _event(db, node, "state_transition", prior="review_requested", new="accepted",
                   actor=actor, at=at)
        else:
            _event(db, node, "review_rejected", actor=reviewer, prior="review_requested",
                   new="review_requested", at=at, payload={"feedback": "wrong"})
        previous = node
    return previous


@contextmanager
def seeded(db) -> Iterator[None]:
    """One sanctioned seeding block: the plan aggregates are rebuilt when it closes.

    The nodes and their events are seeded together, as ``test_measurement_model_chain``
    seeds them, so the recount at teardown judges the history and not the seeding.
    """
    with raw_plan_seed(db):
        yield


def _by_kind(result):
    return {(row["kind"], row["workflow_ref"], row["workflow_step"]): row for row in result["rows"]}


def test_a_task_accepted_first_time_is_one_round(rounds_audit):
    path, read = rounds_audit
    with sqlite3.connect(path) as db, seeded(db):
        _chain(db, "first", rounds=1, at="2026-09-20T05:00:00+00:00")
    row = _by_kind(read())[("agent_review", None, None)]
    assert (row["accepted"], row["first_round"], row["rounds_total"]) == (1, 1, 1)
    assert row["rounds_1"] == 1 and row["rounds_4_plus"] == 0


def test_two_and_four_round_chains_land_in_their_buckets(rounds_audit):
    path, read = rounds_audit
    with sqlite3.connect(path) as db, seeded(db):
        _chain(db, "two", rounds=2, at="2026-09-20T05:00:00+00:00")
        _chain(db, "four", rounds=4, at="2026-09-20T06:00:00+00:00")
    row = _by_kind(read())[("agent_review", None, None)]
    assert row["accepted"] == 2 and row["first_round"] == 0
    assert row["rounds_1"] == 0 and row["rounds_2"] == 1 and row["rounds_3"] == 0
    assert row["rounds_4_plus"] == 1
    # Rounds are the attempts of the chain, so a four-round task is four attempts.
    assert row["rounds_total"] == 6


def test_accept_with_follow_up_is_new_work_not_another_round(rounds_audit):
    path, read = rounds_audit
    with sqlite3.connect(path) as db, seeded(db):
        _node(db, "base", state="accepted_with_followup")
        _event(db, "base", "node_created", actor=AGENT)
        _event(db, "base", "state_transition", prior="review_requested",
               new="accepted_with_followup", actor=AGENT, at="2026-09-20T03:00:00+00:00")
        # Its follow-up is new work: no revision_created links it to the task it came from.
        _node(db, "next", state="accepted", follow_up_of="base")
        _event(db, "next", "node_created", actor=AGENT)
        _event(db, "next", "state_transition", prior="review_requested", new="accepted",
               actor=AGENT, at="2026-09-20T04:00:00+00:00")
    rows = read()["rows"]
    assert sum(row["accepted"] for row in rows) == 2
    assert sum(row["first_round"] for row in rows) == 2
    assert all(row["rounds_2"] == 0 for row in rows)


def test_person_agent_and_unrecorded_reviews_are_separate_kinds(rounds_audit):
    path, read = rounds_audit
    with sqlite3.connect(path) as db, seeded(db):
        _chain(db, "by-person", rounds=1, at="2026-09-20T05:00:00+00:00", actor=PERSON)
        _chain(db, "by-agent", rounds=1, at="2026-09-20T05:30:00+00:00")
        # No actor recorded on the verdict: it lands in 'other', never guessed into a kind.
        _node(db, "unrecorded")
        _event(db, "unrecorded", "node_created", actor=AGENT)
        _event(db, "unrecorded", "state_transition", prior="review_requested", new="accepted",
               actor=None, at="2026-09-20T06:00:00+00:00")
    rows = _by_kind(read())
    assert rows[("person_review", None, None)]["accepted"] == 1
    assert rows[("agent_review", None, None)]["accepted"] == 1
    assert rows[("other", None, None)]["accepted"] == 1


def test_a_task_accepted_with_no_review_is_not_an_agent_review(rounds_audit):
    path, read = rounds_audit
    with sqlite3.connect(path) as db, seeded(db):
        # mark_done on active work: its acceptance event's prior state is not a review.
        _node(db, "self", state="accepted")
        _event(db, "self", "node_created", actor=AGENT)
        _event(db, "self", "state_transition", prior="active", new="accepted", actor=AGENT,
               at="2026-09-20T05:00:00+00:00")
    rows = _by_kind(read())
    assert rows[("no_review", None, None)]["accepted"] == 1
    assert rows[("no_review", None, None)]["first_round"] == 1


def test_a_workflow_gate_step_is_a_kind_of_its_own(rounds_audit):
    path, read = rounds_audit
    with sqlite3.connect(path) as db, seeded(db):
        _chain(db, "gate", rounds=1, at="2026-09-20T05:00:00+00:00", actor=PERSON,
               gate=GATE_PERSON, workflow_ref="build-release", workflow_step="sign")
    row = _by_kind(read())[("workflow_gate", "build-release", "sign")]
    # Who answered it does not move the kind; the step names it and says who checks it.
    assert row["gate_mode"] == "person" and row["accepted"] == 1
    assert ("person_review", None, None) not in _by_kind(read())


def test_another_users_plan_never_appears(rounds_audit):
    path, read = rounds_audit
    with sqlite3.connect(path) as db, seeded(db):
        _chain(db, "mine", rounds=1, at="2026-09-20T05:00:00+00:00")
        _chain(db, "theirs", rounds=1, at="2026-09-20T05:00:00+00:00", plan="foreign-plan")
    assert sum(row["accepted"] for row in read()["rows"]) == 1


def test_an_acceptance_outside_the_window_is_not_counted(rounds_audit):
    path, read = rounds_audit
    with sqlite3.connect(path) as db, seeded(db):
        _chain(db, "early", rounds=1, at="2026-09-19T23:00:00+00:00")
    assert read()["rows"] == []


def test_sent_back_and_still_open_counts_beside_accepted(rounds_audit):
    path, read = rounds_audit
    with sqlite3.connect(path) as db, seeded(db):
        # Sent back by the person; its revision is still being redone.
        _node(db, "open-0", state="closed", sent_back=1)
        _event(db, "open-0", "node_created", actor=PERSON)
        _event(db, "open-0", "review_rejected", actor=PERSON, prior="review_requested",
               new="review_requested", at="2026-09-20T02:00:00+00:00", payload={"feedback": "x"})
        _node(db, "open-revision", state="active", follow_up_of="open-0")
        _event(db, "open-revision", "node_created", actor=PERSON)
        _event(db, "open-revision", "revision_created", actor=PERSON, at="2026-09-20T02:00:00+00:00")
        # Sent back and since accepted: accepted, and never still open.
        _chain(db, "done", rounds=2, at="2026-09-20T04:00:00+00:00")
        # Sent back by an agent, its revision also still open.
        _node(db, "agent-open-0", state="closed", sent_back=1)
        _event(db, "agent-open-0", "node_created", actor=AGENT)
        _event(db, "agent-open-0", "review_rejected", actor=AGENT, prior="review_requested",
               new="review_requested", at="2026-09-20T02:30:00+00:00", payload={"feedback": "x"})
        _node(db, "agent-open-revision", state="review_requested", follow_up_of="agent-open-0")
        _event(db, "agent-open-revision", "node_created", actor=AGENT)
        _event(db, "agent-open-revision", "revision_created", actor=AGENT,
               at="2026-09-20T02:30:00+00:00")
        # Sent back before the window and still open: not this window's send-back.
        _node(db, "old-0", state="closed", sent_back=1)
        _event(db, "old-0", "node_created", actor=AGENT)
        _event(db, "old-0", "review_rejected", actor=AGENT, prior="review_requested",
               new="review_requested", at="2026-09-19T12:00:00+00:00", payload={"feedback": "x"})
        _node(db, "old-revision", state="active", follow_up_of="old-0")
        _event(db, "old-revision", "node_created", actor=AGENT)
        _event(db, "old-revision", "revision_created", actor=AGENT, at="2026-09-19T12:00:00+00:00")
    rows = read()["rows"]
    assert sum(row["still_open_after_send_back"] for row in rows) == 2
    kinds = _by_kind(read())
    assert kinds[("person_review", None, None)]["still_open_after_send_back"] == 1
    assert kinds[("agent_review", None, None)]["still_open_after_send_back"] == 1
    # The chain that was sent back and then accepted is not counted twice.
    assert kinds[("agent_review", None, None)]["accepted"] == 1


def test_distribution_sums_to_accepted_for_every_kind(rounds_audit):
    path, read = rounds_audit
    with sqlite3.connect(path) as db, seeded(db):
        _chain(db, "one", rounds=1, at="2026-09-20T05:00:00+00:00", actor=PERSON)
        _chain(db, "two", rounds=2, at="2026-09-20T05:00:00+00:00", actor=PERSON)
        _chain(db, "three", rounds=3, at="2026-09-20T05:00:00+00:00", actor=PERSON)
        _chain(db, "five", rounds=5, at="2026-09-20T05:00:00+00:00", actor=PERSON)
        _chain(db, "agent", rounds=2, at="2026-09-20T05:00:00+00:00")
    for row in read()["rows"]:
        assert row["accepted"] == sum(row[f"rounds_{bucket}"]
                                      for bucket in ("1", "2", "3", "4_plus"))
        assert row["first_round"] == row["rounds_1"]
        assert row["rounds_total"] >= row["accepted"]


def test_over_seven_days_is_refused(rounds_audit):
    _, read = rounds_audit
    from infra.audit_reads import AuditReadError

    with pytest.raises(AuditReadError) as error:
        read(since="2026-09-13T00:00:00+00:00", until=END)
    assert error.value.category == "invalid_window"


def test_missing_reader_refuses(rounds_audit):
    from infra import audit_reads
    from infra.audit_reads import AuditReadError

    with pytest.raises(AuditReadError) as error:
        audit_reads.read_audit_metric("caller", "owner", "review_rounds", since=START, until=END)
    assert error.value.category == "unavailable"


@pytest.mark.asyncio
async def test_tool_registry_serves_the_metric(rounds_audit):
    from infra import state
    from tools.audit_reads import AuditReadTool
    from tools.registry import ToolRegistry

    path, _ = rounds_audit
    with sqlite3.connect(path) as db, seeded(db):
        _chain(db, "tool", rounds=1, at="2026-09-20T05:00:00+00:00", actor=PERSON)
    tool = AuditReadTool()
    assert "review_rounds" in tool.parameters["properties"]["metric"]["enum"]
    assert "review_rounds" in tool.description
    assert "Minutes are not available" in tool.description
    registry = ToolRegistry()
    registry.register(tool)
    token = state._current_thread_id.set("caller")
    try:
        result = json.loads(await registry.execute(
            "audit_read", {"metric": "review_rounds", "since": START, "until": END}))
    finally:
        state._current_thread_id.reset(token)
    assert result["scope"] == "caller_user"
    assert next(row for row in result["rows"])["accepted"] == 1


@pytest.mark.asyncio
async def test_http_route_serves_the_metric(rounds_audit):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from auth_fixtures import OWNER_TOKEN, OWNER_USER
    from api.audit_reads import router

    path, _ = rounds_audit
    with sqlite3.connect(path) as db, seeded(db):
        db.execute("UPDATE threads SET user_id=? WHERE id='caller'", (OWNER_USER,))
        _chain(db, "http", rounds=1, at="2026-09-20T05:00:00+00:00", actor=PERSON)
    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get(
        "/api/audit/threads/caller/metrics/review_rounds",
        params={"since": START, "until": END},
        headers={"Authorization": f"Bearer {OWNER_TOKEN}"})
    assert response.status_code == 200, response.text
    assert next(row for row in response.json()["rows"])["accepted"] == 1


def test_scale_through_real_reader(rounds_audit):
    """A week of plan history reads inside the deadline, beside ``agent_hours`` on the same DB."""
    path, read = rounds_audit
    nodes = events = 0
    with sqlite3.connect(path) as db, seeded(db):
        db.execute("INSERT INTO threads(id,user_id,project_id,title,created_at,updated_at) "
                   "VALUES ('scale-0','owner','p1','Scale','t','t')")
        db.execute("INSERT INTO plans (id,owner_kind,owner_id,state,revision,created_at,updated_at) "
                   "VALUES ('scale-plan','thread','scale-0','active',1,'t','t')")
        for index in range(1200):
            rounds = index % 4 + 1
            _chain(db, f"s{index}", rounds=rounds, at="2026-09-20T05:00:00+00:00",
                   actor=AGENT if index % 2 else PERSON, plan="scale-plan")
            nodes += rounds
            events += 2 * rounds + (rounds - 1)
    # The same database carries a week of rollup rows, so the comparison the brief asks for
    # is one database, one window and one session, not two fixtures of similar size.
    usage = 50_000
    with sqlite3.connect(path) as db:
        # The rollup's own state row, as test_audit_agent_hours writes it: without its
        # definition the reader treats nothing as covered and reads no rollup rows.
        from api.usage_rollup import definition
        db.execute("INSERT OR REPLACE INTO llm_usage_hourly_state(id,definition,built_through) "
                   "VALUES (1,?,?)", (definition(), "2026-09-27T00"))
        db.executemany(
            "INSERT INTO threads(id,user_id,project_id,title,created_at,updated_at) "
            "VALUES (?,'owner','p1','Scale','t','t')", [(f"scale-{i}",) for i in range(1, 100)])
        db.executemany(
            "INSERT INTO llm_usage_hourly(hour,thread_id,model,source,vendor_account_id,admission,input_tier,"
            "idle_hours,records,prompt_tokens,completion_tokens,cache_creation_tokens,cache_read_tokens,"
            "total_tokens,fresh_tokens,fresh_unknown_records,cost_records,first_at) "
            "VALUES (?,?,?,'test','a','x','x',0,1,10,2,3,4,19,15,0,0,'t')",
            ((f"2026-09-{20 + hour // 24:02d}T{hour % 24:02d}", f"scale-{index % 100}",
              f"codex/model-{index // 4200}")
             for hour in range(168) for index in range(hour, usage, 168)))

    def read_hours() -> dict:
        from api.audit_agent_hours import read_agent_hours
        from infra import audit_reads
        return audit_reads.read_audit_metric(
            "caller", "owner", "agent_hours", since=WEEK, until=WEEK_END,
            agent_hours_reader=read_agent_hours)

    began = monotonic()
    result = read(since=WEEK, until=WEEK_END)
    cold = monotonic() - began
    began = monotonic()
    result = read(since=WEEK, until=WEEK_END)
    warm = monotonic() - began
    began = monotonic()
    hours = read_hours()
    hours_cold = monotonic() - began
    began = monotonic()
    hours = read_hours()
    hours_warm = monotonic() - began
    print(f"SCALE {nodes} nodes {events} events {usage} rollup rows | "
          f"review_rounds cold={cold:.4f}s warm={warm:.4f}s | "
          f"agent_hours cold={hours_cold:.4f}s warm={hours_warm:.4f}s")
    assert sum(row["accepted"] for row in result["rows"]) == 1200
    assert all(row["accepted"] == sum(row[f"rounds_{bucket}"]
                                      for bucket in ("1", "2", "3", "4_plus"))
               for row in result["rows"])
    assert sum(row["calls"] for row in hours["rows"] if row.get("row_type") != "all") == usage
    assert cold < 1.5 and warm < 1.5