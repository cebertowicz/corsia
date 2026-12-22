"""Models counts an accepted task's whole chain: workers at every level and sent-back attempts.

Each call is charged once, to the nearest accepted task above it, and each model is
charged only for the calls it served.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from core.cost_identity import IdentityResolver
from api.measurement_model_cost import query_model_costs, query_recording_gaps
from api.measurement_scope import resolve_grain
from model_identity_fixtures import seed_identity_catalog
from tests.plan_writer_authorizer import raw_plan_seed

# Weeks in UTC as of Monday 2026-10-05: the twelve completed weeks end on 2026-09-28.
GRAIN = resolve_grain("weeks", "UTC", now=datetime(2026, 10, 5, 12, tzinfo=timezone.utc))
# The same grain reduced to its last period alone, so a task accepted earlier is out of range.
LATEST_ONLY = replace(GRAIN, periods=GRAIN.periods[-1:], starts=GRAIN.starts[-2:])
PARAMS = {"scope_project": "all", "scope_agent": None, "user_id": "steve", "grain": GRAIN}
OPUS, SONNET = "claude-code/claude-opus-5-5", "claude-code/claude-sonnet-5-5"  # $4 and $2 per 1M prompt tokens
SETTLED = "2026-09-30T12:00:00Z"
BEFORE = "2026-09-29T12:00:00Z"
AFTER = "2026-10-01T12:00:00Z"


@pytest.fixture
def db(isolated_db):
    from infra.database import get_db

    connection = get_db()
    connection.execute("INSERT INTO threads (id,user_id,title,agent_enabled,agent_status,created_at,updated_at) VALUES ('root','steve','root',1,'active','t','t')")
    connection.execute("INSERT INTO plans (id,owner_kind,owner_id,state,revision,created_at,updated_at) VALUES ('plan','thread','root','active',1,'t','t')")
    seed_identity_catalog(connection)
    try:
        yield connection
    finally:
        connection.close()


def _worker(db, thread: str, plan: str, parent_plan: str) -> None:
    """A spawned thread with its own plan nested under ``parent_plan``."""
    db.execute("INSERT INTO threads (id,user_id,title,agent_enabled,agent_status,spawned_by,created_at,updated_at) VALUES (?,'steve',?,1,'active','root','t','t')", (thread, thread))
    db.execute("INSERT INTO plans (id,owner_kind,owner_id,parent_plan_id,state,revision,created_at,updated_at) VALUES (?,'thread',?,?,'active',1,'t','t')", (plan, thread, parent_plan))


def _node(db, node: str, plan: str = "plan", *, parent: str | None = None, state: str = "accepted", at: str | None = SETTLED,
          worker: str | None = None, follow_up_of: str | None = None, revision: bool = False, rejected: bool = False) -> None:
    """One task node; an accepted one carries its acceptance event, a sent-back one its rejection."""
    with raw_plan_seed(db):
        db.execute("INSERT INTO plan_nodes (id,plan_id,parent_id,order_key,kind,title,acceptance_criteria,state,spawned_thread_id,follow_up_of,commitment_id,requirements_revision,revision,created_at,updated_at) VALUES (?,?,?,1,'task','task','done',?,?,?,?,1,1,'t','t')",
                   (node, plan, parent, state, worker, follow_up_of, node))
        event = "INSERT INTO plan_node_events (id,node_id,provenance,event,prior_state,new_state,payload_json,created_at) VALUES (?,?,'test',?,?,?,?,?)"
        if state == "accepted" and at:
            db.execute(event, (f"accept-{node}", node, "accepted", "active", "accepted", None, at))
        if rejected:
            db.execute(event, (f"reject-{node}", node, "review_rejected", "active", "review_requested", None, BEFORE))
        if revision:
            db.execute(event, (f"revision-{node}", node, "revision_created", None, None, None, BEFORE))


def _attach(db, node: str, child_plan: str) -> None:
    db.execute("INSERT INTO plan_node_events (id,node_id,provenance,event,payload_json,created_at) VALUES (?,?,'test','spawned_thread_attached',?,'2026-09-29T00:00:00Z')",
               (f"attach-{node}-{child_plan}", node, json.dumps({"child_plan_id": child_plan})))


_calls = iter(range(10_000))


def _call(db, node: str | None, model: str = OPUS, at: str = BEFORE, thread: str = "root") -> None:
    plan = ("plan", node, "attempt", node, "execution") if node else (None,) * 5
    db.execute("INSERT INTO llm_usage (id,thread_id,model,prompt_tokens,completion_tokens,cache_creation_tokens,cache_read_tokens,total_tokens,source,created_at,plan_id,plan_node_id,plan_attempt_id,plan_commitment_id,plan_usage_role) VALUES (?,?,?,1000000,0,0,0,1000000,'external_harness:claude-code',?,?,?,?,?,?)",
               (f"call-{next(_calls)}", thread, model, at, *plan))


def _chains(db, params=PARAMS) -> dict[tuple[str, str], dict]:
    return {(row["task_id"], row["model"]): row for row in query_model_costs(db, params, IdentityResolver(db))}


def _records(db, **kwargs) -> Counter:
    return Counter({key: row["records"] for key, row in _chains(db, **kwargs).items()})


def test_a_task_counts_its_workers_two_levels_down_on_another_model(db):
    _node(db, "task", worker="w1")
    _worker(db, "w1", "w1plan", "plan")
    _attach(db, "task", "w1plan")
    _node(db, "step", "w1plan", worker="w2")
    _worker(db, "w2", "w2plan", "w1plan")
    _attach(db, "step", "w2plan")
    _node(db, "leaf", "w2plan", state="active", at=None)
    _call(db, "task")
    _call(db, "step", SONNET, thread="w1")
    _call(db, "leaf", OPUS, thread="w2")
    _call(db, "leaf", SONNET, thread="w2")
    _call(db, None, SONNET, thread="w1")  # a worker call with no task is never attributed
    assert _records(db) == Counter({("task", OPUS): 2, ("task", SONNET): 2})


def test_every_sent_back_attempt_is_counted_once_with_the_accepted_revision(db):
    _node(db, "attempt", state="review_requested", at=None, rejected=True)
    _node(db, "second", state="review_requested", at=None, rejected=True, follow_up_of="attempt", revision=True)
    _node(db, "third", follow_up_of="second", revision=True)
    _call(db, "attempt", SONNET)
    _call(db, "second", SONNET)
    _call(db, "third")
    assert _records(db) == Counter({("third", OPUS): 1, ("third", SONNET): 2})


def test_an_ordinary_follow_up_does_not_pull_its_source_into_its_chain(db):
    _node(db, "source", state="accepted")
    _node(db, "follow-up", follow_up_of="source")  # accept-with-follow-up writes no revision_created
    _call(db, "source")
    _call(db, "follow-up", SONNET)
    assert _records(db) == Counter({("source", OPUS): 1, ("follow-up", SONNET): 1})


def test_each_model_is_charged_only_its_own_calls_and_the_task_counts_under_each(db):
    _node(db, "task", worker="w1")
    _worker(db, "w1", "w1plan", "plan")
    _attach(db, "task", "w1plan")
    _node(db, "work", "w1plan", state="active", at=None)
    for _ in range(2):
        _call(db, "task", OPUS)
    _call(db, "work", SONNET, thread="w1")
    chains = _chains(db)
    assert {key for key in chains if key[0] == "task"} == {("task", OPUS), ("task", SONNET)}
    assert chains[("task", OPUS)]["dollars"] == pytest.approx(2 * 4.0)
    assert chains[("task", SONNET)]["dollars"] == pytest.approx(2.0)


def test_a_predecessor_also_reached_through_the_tree_is_counted_once(db):
    _node(db, "task")
    _node(db, "first", parent="task", state="review_requested", at=None, rejected=True)
    _node(db, "retry", parent="task", state="active", at=None, follow_up_of="first", revision=True)
    _call(db, "task")
    _call(db, "first")
    _call(db, "retry")
    chains = _chains(db)
    assert chains[("task", OPUS)]["records"] == 3
    assert chains[("task", OPUS)]["dollars"] == pytest.approx(3 * 4.0)


def test_a_nested_accepted_task_keeps_its_own_subtree_and_revision_chain(db):
    _node(db, "outer", worker="w1")
    _worker(db, "w1", "w1plan", "plan")
    _attach(db, "outer", "w1plan")
    _node(db, "worker-step", "w1plan", state="active", at=None)
    _node(db, "inner", parent="outer", worker="w2")
    _worker(db, "w2", "w2plan", "plan")
    _attach(db, "inner", "w2plan")
    _node(db, "inner-step", "w2plan", state="active", at=None)
    _node(db, "first", parent="outer", state="review_requested", at=None, rejected=True)
    _node(db, "revised", parent="outer", follow_up_of="first", revision=True)
    _call(db, "outer")
    _call(db, "worker-step", SONNET, thread="w1")
    _call(db, "inner", SONNET)
    _call(db, "inner-step", SONNET, thread="w2")
    _call(db, "first", SONNET)
    _call(db, "revised")
    assert _records(db) == Counter({
        ("outer", OPUS): 1, ("outer", SONNET): 1,
        ("inner", SONNET): 2,
        ("revised", OPUS): 1, ("revised", SONNET): 1,
    })


def test_a_nested_task_accepted_in_another_period_still_owns_its_calls(db):
    _node(db, "outer")
    _node(db, "inner", parent="outer", at="2026-09-15T12:00:00Z")
    _call(db, "outer")
    _call(db, "inner", SONNET, at="2026-09-14T12:00:00Z")
    assert _records(db, params={**PARAMS, "grain": LATEST_ONLY}) == Counter({("outer", OPUS): 1})


def test_the_acceptance_cutoff_applies_to_workers_and_attempts(db):
    _node(db, "task", worker="w1")
    _worker(db, "w1", "w1plan", "plan")
    _attach(db, "task", "w1plan")
    _node(db, "work", "w1plan", state="active", at=None)
    _call(db, "work", SONNET, at=AFTER, thread="w1")
    _call(db, "task")
    assert _records(db) == Counter({("task", OPUS): 1})


def test_a_recording_failure_anywhere_in_the_chain_marks_the_task(db):
    _node(db, "task", worker="w1")
    _worker(db, "w1", "w1plan", "plan")
    _attach(db, "task", "w1plan")
    _node(db, "work", "w1plan", state="active", at=None)
    _node(db, "late", "w1plan", state="active", at=None)
    failed = "INSERT INTO plan_node_events (id,node_id,provenance,event,created_at) VALUES (?,?,'test','usage_recording_failed',?)"
    db.execute(failed, ("after", "late", AFTER))
    assert query_recording_gaps(db, PARAMS) == set()
    db.execute(failed, ("before", "work", BEFORE))
    assert query_recording_gaps(db, PARAMS) == {"task"}


def _fail(db, node: str, at: str = SETTLED) -> None:
    with raw_plan_seed(db):
        db.execute("INSERT INTO plan_node_events (id,node_id,provenance,event,prior_state,new_state,created_at) "
                   "VALUES (?,?,'test','failed','active','failed',?)", (f"fail-{node}", node, at))


def _seeded(db, task_ids: set[str]) -> dict[str, float]:
    """Each chain's dollars for ``task_ids``, accepted and seeded, walked once as the verdict reads them."""
    from api.measurement_model_cost import clear_chain, materialize_chain

    chain = materialize_chain(db, PARAMS, task_ids, seeded=True)
    try:
        rows = query_model_costs(db, PARAMS, IdentityResolver(db), task_ids=task_ids, chain_rows=chain)
    finally:
        clear_chain(db)
    dollars: Counter = Counter()
    for row in rows:
        dollars[row["task_id"]] += row["dollars"]
    return dict(dollars)


def test_a_failed_task_no_accepted_chain_reaches_is_a_seed_read_to_its_own_terminal_time(db):
    _node(db, "lost", state="failed")
    _fail(db, "lost")
    _call(db, "lost")
    _call(db, "lost", SONNET, at=AFTER)
    assert _seeded(db, {"lost"}) == {"lost": pytest.approx(4)}
    assert _chains(db) == {}


def _in_run(db, node: str, plan: str = "plan") -> None:
    """Put ``node`` under a workflow run's phase, as run materialization places a step."""
    with raw_plan_seed(db):
        db.execute("INSERT INTO plan_nodes (id,plan_id,order_key,kind,title,acceptance_criteria,state,commitment_id,requirements_revision,revision,workflow_ref,created_at,updated_at) "
                   "VALUES (?,?,1,'phase','run','done','active',?,1,1,'decision-brief','t','t')", (f"run-{node}", plan, f"run-{node}"))
        db.execute("UPDATE plan_nodes SET parent_id=? WHERE id=?", (f"run-{node}", node))


def test_seeds_never_change_an_accepted_tasks_chain_nor_count_what_it_holds_twice(db):
    _node(db, "top")
    _in_run(db, "top")
    _node(db, "broke", parent="top", state="failed")
    _fail(db, "broke")
    _call(db, "top", SONNET)
    _call(db, "broke", SONNET)  # under the accepted task: its chain holds the call, nothing seeds it again
    assert {key: row["dollars"] for key, row in _chains(db).items()} == {("top", SONNET): pytest.approx(4)}
    assert _seeded(db, {"top", "broke"}) == {"top": pytest.approx(4)}


def test_a_sent_back_task_is_only_walked_from_its_revision(db):
    _node(db, "sent", state="closed")
    _fail(db, "sent")
    _node(db, "again", state="failed", follow_up_of="sent", revision=True)
    _fail(db, "again")
    _call(db, "sent")
    _call(db, "again", SONNET)
    assert _seeded(db, {"sent", "again"}) == {"again": pytest.approx(6)}


def test_a_seed_stops_at_another_seeds_attempts(db):
    _node(db, "outer", state="closed")
    _fail(db, "outer")
    _node(db, "inner", parent="outer", state="failed")
    _fail(db, "inner")
    _call(db, "outer", SONNET)
    _call(db, "inner")
    assert _seeded(db, {"outer", "inner"}) == {"outer": pytest.approx(2), "inner": pytest.approx(4)}


def test_whether_a_task_is_a_seed_does_not_depend_on_which_tasks_are_read(db):
    _node(db, "step")
    _in_run(db, "step")
    _node(db, "nested", parent="step", state="failed")
    _fail(db, "nested")
    _call(db, "step", SONNET)
    _call(db, "nested")
    assert _seeded(db, {"nested"}) == {}  # the accepted step's chain holds it, though that step is not read
    assert _seeded(db, {"step", "nested"}) == {"step": pytest.approx(6)}


def test_a_task_held_only_by_accepted_tasks_outside_every_run_is_a_seed_whichever_tasks_are_read(db):
    _node(db, "handoff")  # accepted, in no run: no run's step counts what it holds
    _node(db, "nested", parent="handoff", state="failed")
    _fail(db, "nested")
    _call(db, "handoff", SONNET)
    _call(db, "nested")
    assert _seeded(db, {"nested"}) == {"nested": pytest.approx(4)}
    # Read together, each keeps its figure: no run holds both, so no run's price counts the call twice.
    assert _seeded(db, {"handoff", "nested"}) == {"handoff": pytest.approx(6), "nested": pytest.approx(4)}
    assert {key: row["dollars"] for key, row in _chains(db).items()} == {("handoff", OPUS): pytest.approx(4),
                                                                        ("handoff", SONNET): pytest.approx(2)}


def test_a_seed_is_reached_through_a_worker_plan_by_the_node_that_delegated_to_it(db):
    _node(db, "step", worker="w1")
    _in_run(db, "step")
    _worker(db, "w1", "w1plan", "plan")
    _attach(db, "step", "w1plan")
    _node(db, "leaf", "w1plan", state="failed")
    _fail(db, "leaf")
    _call(db, "leaf", thread="w1")
    assert _seeded(db, {"leaf"}) == {}


def test_a_workers_task_is_a_seed_when_the_task_that_delegated_to_it_is_in_no_run(db):
    _node(db, "handoff", worker="w1")
    _worker(db, "w1", "w1plan", "plan")
    _attach(db, "handoff", "w1plan")
    _node(db, "leaf", "w1plan", state="failed")
    _fail(db, "leaf")
    _call(db, "leaf", thread="w1")
    assert _seeded(db, {"leaf"}) == {"leaf": pytest.approx(4)}


def test_a_seed_accepted_then_accepted_with_followup_is_read_to_its_first_acceptance(db):
    _node(db, "kept", state="accepted_with_followup", at=None)
    with raw_plan_seed(db):
        db.execute("INSERT INTO plan_node_events (id,node_id,provenance,event,created_at) "
                   "VALUES ('fix-kept','kept','test','correction_created',?)", (BEFORE,))
        for state, at in (("accepted", BEFORE), ("accepted_with_followup", SETTLED)):
            db.execute("INSERT INTO plan_node_events (id,node_id,provenance,event,prior_state,new_state,created_at) "
                       "VALUES (?,'kept','test',?,'active',?,?)", (f"end-{state}", state, state, at))
    _call(db, "kept", at="2026-09-29T06:00:00Z")
    _call(db, "kept", at="2026-09-29T18:00:00Z")  # after the first acceptance, before the later transition
    assert _seeded(db, {"kept"}) == {"kept": pytest.approx(4)}


PROV = "test.measurement_model_chain"


def _rejected_run_round(db, monkeypatch):
    """A real rejection under a run phase: task ``T1`` under phase ``R`` is rejected through the
    plans API, its revision ``T2`` lands under ``R`` and is accepted, and task ``X`` sits under ``T1``.

    Every plan row and event here is written by the real writers (``add_node``, ``activate``,
    ``fail_node``, ``request_review``/``review_evidence.submit``, ``reject_submission``,
    ``transition_node``); only the writers' clock is frozen, inside the served range, so the
    reject and acceptance events land in the grain. Returns ``(phase, sent_back, revision, held)``.
    """
    from plans import admission, mutations, rejection, review_evidence, service

    monkeypatch.setattr("plans.service._now", lambda: SETTLED)
    assert service.ensure_plan("thread", "root", db=db).id == "plan"
    phase = service.add_node("plan", kind="phase", title="run", acceptance_criteria="the run is proven",
                             workflow_ref="decision-brief", actor_id="steve", provenance=PROV, db=db)
    sent_back = service.add_node("plan", kind="task", title="first", acceptance_criteria="first is proven",
                                 parent_id=phase.id, workflow_step="first-step", difficulty="routine",
                                 actor_id="steve", provenance=PROV, db=db)
    held = service.add_node("plan", kind="task", title="held", acceptance_criteria="held is proven",
                            parent_id=sent_back.id, actor_id="steve", provenance=PROV, db=db)
    with service._write(db):
        admission.activate(sent_back.id, expected_revision=sent_back.revision,
                           actor_id="steve", provenance=PROV, db=db)
        admission.activate(held.id, expected_revision=held.revision, actor_id="steve", provenance=PROV, db=db)
        mutations.fail_node(held.id, actor_id="steve", provenance=PROV, db=db)
        admission.release(held.id, "failed", db=db)
    current = service.get_node(sent_back.id, db=db)
    review_evidence.submit(current.id, evidence="first is done", expected_revision=current.revision,
                           actor_id="steve", provenance=PROV, db=db)
    _rejected, revision, _replayed = rejection.reject_submission(
        sent_back.id, feedback="Not yet", actor_id="steve", provenance=PROV, db=db)
    with service._write(db):
        admission.release(sent_back.id, "review_rejected", db=db)
    service.transition_node(revision.id, "active", actor_id="steve", provenance=PROV, db=db)
    mutations.request_review(revision.id, evidence="first is done", actor_id="steve", provenance=PROV, db=db)
    service.transition_node(revision.id, "accepted", verification_result="passed",
                            verified_by="steve", actor_id="steve", provenance=PROV, db=db)
    assert revision.follow_up_of == sent_back.id
    return phase, sent_back, revision, held


def test_a_rejected_task_under_a_run_phase_is_not_a_seed_once_its_revision_is_accepted(db, monkeypatch):
    """The calls under a sent-back task belong to the accepted revision's chain, so no run
    prices them again as seeds -- and the seeds read must see that even when the accepted
    revision itself is not among the read task ids (its id reaches the test only through
    the sent-back task's forward revision link)."""
    _phase, sent_back, revision, held = _rejected_run_round(db, monkeypatch)
    _call(db, held.id)
    assert (revision.id, OPUS) in _chains(db)  # the real round made an in-range outcome holding the call
    assert _seeded(db, {sent_back.id}) == {}
    assert _seeded(db, {held.id, sent_back.id}) == {}


def test_the_seeds_of_a_round_under_a_run_never_depend_on_which_tasks_are_read(db, monkeypatch):
    _phase, sent_back, revision, held = _rejected_run_round(db, monkeypatch)
    _call(db, held.id)
    assert _seeded(db, {held.id}) == _seeded(db, {held.id, sent_back.id}) == {}
