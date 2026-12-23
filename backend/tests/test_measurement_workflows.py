"""The Workflows read: coverage and every per-run field, each checked against the module that owns it.

The clock is pinned (``NOW``), so the window is fixed: a Monday with the four completed weeks before it,
2026-09-21 to 2026-10-18. Runs, steps and the run's own record are seeded as the plan tables hold them, and
each run's record is written by ``plans.run_end`` itself rather than copied in.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from api.measurement_workflows import workflow_runs
from core.measurement_scope import Grain, MeasurementScope, resolve_grain
from model_identity_fixtures import seed_identity_catalog, seed_manifest
from tests.plan_writer_authorizer import raw_plan_seed
from tests.test_workflow_verdict_read import correction

NOW = datetime(2026, 10, 19, 12, tzinfo=timezone.utc)
WINDOW = {"from": "2026-09-21", "to": "2026-10-18"}
V3 = "20261001aa:0e2f1c9d3b4a5f60718293a4b5c6d7e8f9012345"
V4 = "20261010bb:9ab4f7e6d5c4b3a2918273645f4e3d2c1b0a9876"
CLOSE = "month-end-close"
INVOICE = "invoice-follow-up"
OPUS = "claude-opus-5-5"


@pytest.fixture(autouse=True)
def measured_owners(monkeypatch):
    """Resolve a workflow's measure owner through the shipped live rule, stubbed as its own test stubs it.

    ``tools.workflow_owners`` reads the owner thread's own skill folder, which a unit fixture has none of.
    """
    from core import workflow_verdict_read

    def owners(thread_id, _db):
        if thread_id != "root":
            return {}
        return {CLOSE: SimpleNamespace(skill_dir=Path(f"/workflows/{CLOSE}"), owner=thread_id, named=None)}

    monkeypatch.setattr(workflow_verdict_read, "thread_workflow_owners", owners)


@pytest.fixture
def db(isolated_db):
    from infra.database import get_db

    connection = get_db()
    connection.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('alpha','Alpha','t','t')")
    thread(connection, "root", title="Books agent")
    thread(connection, "billing", title="Billing agent")
    plan(connection, "plan-root", "root")
    plan(connection, "plan-billing", "billing")
    seed_identity_catalog(connection)
    seed_manifest(connection, "m", "claude-code", OPUS, "catalog")
    try:
        yield connection
    finally:
        connection.close()


def thread(db, thread_id: str, *, title: str) -> None:
    db.execute("INSERT INTO threads (id,user_id,title,project_id,agent_enabled,agent_status,created_at,updated_at) "
               "VALUES (?,'steve',?,'alpha',1,'active','t','t')", (thread_id, title))


def plan(db, plan_id: str, thread_id: str) -> None:
    db.execute("INSERT INTO plans (id,owner_kind,owner_id,state,revision,created_at,updated_at) "
               "VALUES (?,'thread',?,'active',1,'t','t')", (plan_id, thread_id))


def phase(db, node_id: str, plan_id: str, *, workflow: str = CLOSE, version: str | None = V3,
          created: str, state: str = "accepted", ended: str = "2026-10-19T00:00:00Z") -> None:
    """A run: the phase that carries the workflow, as ``plans.workflow_fields`` writes it."""
    with raw_plan_seed(db):
        db.execute("INSERT INTO plan_nodes (id,plan_id,parent_id,order_key,kind,title,acceptance_criteria,state,"
                   "size,workflow_ref,workflow_version,commitment_id,requirements_revision,revision,created_at,"
                   "updated_at) VALUES (?,?,NULL,1,'phase',?,'Run recorded',?,'M',?,?,?,1,1,?,?)",
                   (node_id, plan_id, f"Run {workflow}", state, workflow, version, node_id, created, ended))


def step(db, node_id: str, plan_id: str, parent: str, step_id: str, *, title: str, workflow: str = CLOSE,
         version: str | None = V3, required: bool = True, gate: str | None = None, mode: str | None = None,
         state: str = "accepted", created: str, ended: str, order: int = 0, follows: str | None = None,
         closed_by_run: bool = False) -> None:
    """One step of a run, with the creation flags ``plans.run_end`` reads its record from."""
    created_payload = {"workflow_required": required, "workflow_by": "agent"}
    if gate is not None:
        created_payload.update({"workflow_gate": gate, "workflow_gate_mode": mode or "person"})
    with raw_plan_seed(db):
        db.execute("INSERT INTO plan_nodes (id,plan_id,parent_id,follow_up_of,order_key,kind,title,"
                   "acceptance_criteria,state,difficulty,size,workflow_ref,workflow_version,workflow_step,"
                   "commitment_id,requirements_revision,revision,created_at,updated_at) "
                   "VALUES (?,?,?,?,?,'task',?,'Check',?,'routine','M',?,?,?,?,1,1,?,?)",
                   (node_id, plan_id, parent, follows, order, title, state, workflow, version, step_id, node_id,
                    created, ended))
        db.execute("INSERT INTO plan_node_events (id,node_id,provenance,event,payload_json,created_at) "
                   "VALUES (?,?,'plans.workflow_run','node_created',?,?)",
                   (f"created-{node_id}", node_id, json.dumps(created_payload), created))
        if state == "closed" and closed_by_run:
            db.execute("INSERT INTO plan_node_events (id,node_id,provenance,event,prior_state,new_state,created_at) "
                       "VALUES (?,?,'plans.workflow_run','state_transition','pending','closed',?)",
                       (f"end-{node_id}", node_id, ended))
        elif state != "pending":
            db.execute("INSERT INTO plan_node_events (id,node_id,provenance,event,prior_state,new_state,created_at) "
                       "VALUES (?,?,'test',?,'active',?,?)", (f"end-{node_id}", node_id, state, state, ended))


def usage(db, usage_id: str, node_id: str, at: str, *, model: str = "claude-code/opus",
          prompt: int = 1_000_000, source: str = "external_harness:claude-code",
          manifest: str | None = "m") -> None:
    """One priced call, inside the step's own working window (the chain reads a node to its end)."""
    db.execute("INSERT INTO llm_usage (id,thread_id,model,prompt_tokens,completion_tokens,cache_creation_tokens,"
               "cache_read_tokens,total_tokens,source,created_at,plan_id,plan_node_id,plan_attempt_id,"
               "plan_commitment_id,plan_usage_role,context_manifest_id) VALUES (?,'root',?,?,0,0,0,?,"
               "?,?,?,?,'attempt',?,'execution',?)",
               (usage_id, model, prompt, prompt, source, at, "plan-root", node_id, node_id, manifest))


def turn(db, turn_id: str, node_id: str, *, started: str, ended: str, thread_id: str = "root") -> None:
    """One turn of working time on a node, which is what the cost rollup counts as working."""
    db.execute("INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,ended_at,boot_epoch,"
               "plan_id,plan_node_id,plan_attempt_id,plan_commitment_id,plan_usage_role) "
               "VALUES (?,?,0,?,'completed',?,?,'boot','plan-root',?,'attempt',?,'execution')",
               (turn_id, thread_id, OPUS, started, ended, node_id, node_id))


def task(db, node_id: str, plan_id: str, *, created: str, title: str = "A task outside any workflow",
         origin: str | None = None, follows: str | None = None) -> None:
    """An accepted task that ran under no workflow, which coverage counts in the denominator only.

    ``origin`` is the provenance its writer stamps on ``node_created``; ``None`` seeds no creation event.
    """
    with raw_plan_seed(db):
        db.execute("INSERT INTO plan_nodes (id,plan_id,parent_id,follow_up_of,order_key,kind,title,"
                   "acceptance_criteria,state,commitment_id,requirements_revision,revision,created_at,updated_at) "
                   "VALUES (?,?,NULL,?,1,'task',?,'done','accepted',?,1,1,?,?)",
                   (node_id, plan_id, follows, title, node_id, created, created))
        if origin is not None:
            db.execute("INSERT INTO plan_node_events (id,node_id,provenance,event,created_at) "
                       "VALUES (?,?,?,'node_created',?)", (f"created-{node_id}", node_id, origin, created))
    with raw_plan_seed(db):
        db.execute("INSERT INTO plan_node_events (id,node_id,provenance,event,prior_state,new_state,created_at) "
                   "VALUES (?,?,'test','accepted','active','accepted',?)", (f"end-{node_id}", node_id, created))


def end_run(db, node_id: str, state: str) -> None:
    """Let ``plans.run_end`` write the run's own record once its last step settled."""
    from plans import run_end

    with raw_plan_seed(db):
        run_end.record_if_ended(db, node_id, state)
        db.commit()


def gate_answer(db, node_id: str, *, verdict: str, at: str, comments: tuple[str, ...] = ()) -> None:
    """The person's answer on a step and the comments they left with it, as ``plans.user_ask_release`` records it."""
    detail = {"verdict": verdict, "feedback_ids": {"comments": list(comments), "suggestions": [], "edits": []}}
    with raw_plan_seed(db):
        db.execute("INSERT INTO plan_node_events (id,node_id,provenance,event,payload_json,created_at) "
                   "VALUES (?,?,'user.ask_cleared','hold_cleared',?,?)",
                   (f"answer-{verdict}-{node_id}-{at}", node_id, json.dumps({"detail": detail}), at))
        db.commit()


def send_back(db, node_id: str, *, actor: str | None, at: str) -> None:
    """A rejection and its fact; ``actor`` is ``user:<id>``, an agent's thread, or None for a settled review."""
    from core.sent_back_corrections import record_rejection_correction

    event = f"rejected-{node_id}"
    with raw_plan_seed(db):
        db.execute("INSERT INTO plan_node_events (id,node_id,actor_id,provenance,event,payload_json,created_at) "
                   "VALUES (?,?,?,'test','review_rejected',?,?)",
                   (event, node_id, actor, json.dumps({"feedback": "Two accounts are missing."}), at))
        db.execute("UPDATE plan_nodes SET sent_back=1 WHERE id=? AND state='closed'", (node_id,))
        record_rejection_correction(db, event)
        db.commit()


def measure(db, owner: str, workflow: str, *, name: str = "balanced") -> None:
    """One owner-declared KPI, which is what records who owns a workflow."""
    db.execute("INSERT INTO measure_definitions (owner_thread_id,kind,name,version,spec_json,file_path,"
               "file_sha256,synced_at) VALUES (?,'kpi',?,1,?,?, 'sha','2026-10-01T00:00:00Z')",
               (owner, name, json.dumps({"better": "lower", "review": 0.2, "target": 0.1, "can_decide": False}),
                f"/workflows/{workflow}/measures.yaml"))


def seed() -> None:
    """Two workflow versions of one workflow and a second workflow, with one run per case."""
    from infra.database import get_db

    db = get_db()
    try:
        measure(db, "root", CLOSE)
        # A clean version 3 run: both required steps done, one gate round, priced, 20 minutes working.
        phase(db, "close-v3-a", "plan-root", version=V3, created="2026-10-07T09:00:00Z")
        step(db, "a-gather", "plan-root", "close-v3-a", "gather", title="Gather statements", order=0,
             created="2026-10-07T09:10:00Z", ended="2026-10-07T09:30:00Z")
        step(db, "a-reconcile", "plan-root", "close-v3-a", "reconcile", title="Reconcile accounts", order=1,
             gate="acceptance", created="2026-10-07T09:40:00Z", ended="2026-10-07T10:00:00Z")
        usage(db, "u-a-gather", "a-gather", "2026-10-07T09:20:00Z")
        turn(db, "t-a-gather", "a-gather", started="2026-10-07T09:10:00Z", ended="2026-10-07T09:30:00Z")
        gate_answer(db, "a-reconcile", verdict="approved", at="2026-10-07T10:00:00Z")
        end_run(db, "a-reconcile", "accepted")

        # A version 4 run whose required step the agent failed: the rest never ran.
        phase(db, "close-v4-b", "plan-root", version=V4, created="2026-10-14T09:00:00Z", state="closed")
        step(db, "b-gather", "plan-root", "close-v4-b", "gather", title="Gather statements", order=0,
             state="failed", created="2026-10-14T09:10:00Z", ended="2026-10-14T09:40:00Z")
        step(db, "b-reconcile", "plan-root", "close-v4-b", "reconcile", title="Reconcile accounts", order=1,
             gate="acceptance", state="closed", closed_by_run=True,
             created="2026-10-14T09:10:00Z", ended="2026-10-14T09:40:00Z")
        usage(db, "u-b-gather", "b-gather", "2026-10-14T09:20:00Z")
        turn(db, "t-b-gather", "b-gather", started="2026-10-14T09:10:00Z", ended="2026-10-14T09:25:00Z")
        end_run(db, "b-gather", "failed")

        # A version 4 run the person sent back at the gate, then it settled: two gate rounds.
        phase(db, "close-v4-c", "plan-root", version=V4, created="2026-10-15T09:00:00Z")
        step(db, "c-gather", "plan-root", "close-v4-c", "gather", title="Gather statements", order=0,
             created="2026-10-15T09:10:00Z", ended="2026-10-15T09:20:00Z")
        step(db, "c-reconcile", "plan-root", "close-v4-c", "reconcile", title="Reconcile accounts", order=1,
             gate="acceptance", state="accepted_with_followup", created="2026-10-15T09:30:00Z",
             ended="2026-10-15T10:00:00Z")
        step(db, "c-reconcile-2", "plan-root", "close-v4-c", "reconcile", title="Reconcile accounts", order=2,
             gate="acceptance", follows="c-reconcile", created="2026-10-15T10:30:00Z",
             ended="2026-10-15T11:00:00Z")
        usage(db, "u-c-gather", "c-gather", "2026-10-15T09:15:00Z")
        turn(db, "t-c-gather", "c-gather", started="2026-10-15T09:10:00Z", ended="2026-10-15T09:20:00Z")
        gate_answer(db, "c-reconcile", verdict="changes_requested", at="2026-10-15T10:14:00Z")
        send_back(db, "c-reconcile", actor="root", at="2026-10-15T10:15:00Z")
        end_run(db, "c-reconcile-2", "accepted")

        # A version 3 run that settled clean and was corrected by the person two days later.
        phase(db, "close-v3-d", "plan-root", version=V3, created="2026-10-16T09:00:00Z")
        step(db, "d-report", "plan-root", "close-v3-d", "report", title="Draft close report", order=0,
             required=False, created="2026-10-16T09:10:00Z", ended="2026-10-16T09:30:00Z")
        turn(db, "t-d-report", "d-report", started="2026-10-16T09:10:00Z", ended="2026-10-16T09:40:00Z")
        end_run(db, "d-report", "accepted")
        correction(db, "msg-d", "d-report", at="2026-10-18T12:00:00Z")

        # A run of the same workflow before the window opened, and an unversioned run inside it.
        phase(db, "close-v3-old", "plan-root", version=V3, created="2026-08-31T09:00:00Z",
              ended="2026-09-01T09:00:00Z")
        step(db, "old-gather", "plan-root", "close-v3-old", "gather", title="Gather statements", order=0,
             created="2026-08-31T09:10:00Z", ended="2026-09-01T09:00:00Z")
        end_run(db, "old-gather", "accepted")
        phase(db, "close-unversioned", "plan-root", version=None, created="2026-10-13T09:00:00Z")
        step(db, "un-gather", "plan-root", "close-unversioned", "gather", title="Gather statements",
             version=None, created="2026-10-13T09:10:00Z", ended="2026-10-13T09:20:00Z")
        end_run(db, "un-gather", "accepted")

        # A second workflow, run once by another agent, with an unpriced call.
        phase(db, "invoice-1", "plan-billing", workflow=INVOICE, version=V3, created="2026-10-12T09:00:00Z")
        step(db, "i-send", "plan-billing", "invoice-1", "send", title="Send the reminder",
             workflow=INVOICE, created="2026-10-12T09:10:00Z", ended="2026-10-12T09:20:00Z")
        usage(db, "u-i-send", "i-send", "2026-10-12T09:15:00Z", model="codex/gpt-5.6-terra",
              source="external_harness:codex", manifest=None)
        end_run(db, "i-send", "accepted")

        # Two tasks that ran under no workflow at all.
        task(db, "plain-1", "plan-root", created="2026-10-08T09:00:00Z")
        task(db, "plain-2", "plan-root", created="2026-10-09T09:00:00Z")
        db.commit()
    finally:
        db.close()


def table(scope: MeasurementScope | None = None, *, now: datetime = NOW, **asked: Any) -> dict[str, Any]:
    """The section's table (or, with ``workflow=``, one opened workflow) for the pinned grain and scope.

    An opened workflow named with no ``offset`` is read page by page, two runs at a time unless ``limit`` says
    otherwise, and put back together as one entry with its ``history`` and its window's ``runs``: every test
    that reads an opened workflow this way also checks that its pages add up to the whole.
    """
    from infra.database import get_db

    grain: Grain = resolve_grain("weeks", "UTC", now=now)
    connection = get_db()
    try:
        if asked.get("workflow") is None or "offset" in asked:
            return workflow_runs(connection, "steve", scope or MeasurementScope("all", None), grain, now=now, **asked)
        return whole_entry(lambda offset: workflow_runs(
            connection, "steve", scope or MeasurementScope("all", None), grain, now=now,
            **{"limit": 2, **asked, "offset": offset}))
    finally:
        connection.close()


PAGED = ("history", "weekly", "versions", "agent_measures")


def whole_entry(page_at: Any) -> dict[str, Any]:
    """Every page of one opened workflow, following ``next_offset``, as one entry with ``history`` and ``runs``.

    Each page must carry the same figures, verdict, summary and steps; its runs, weekly points, versions and
    agents' figures are the next slice of each, and no page is longer than the limit asked.
    """
    first = page = page_at(0)
    if not page["workflows"]:
        assert (page["total"], page["next_offset"]) == (0, None)
        return page
    common = {key: value for key, value in first["workflows"][0].items() if key not in PAGED}
    lists: dict[str, list[Any]] = {key: [] for key in PAGED}
    while True:
        (entry,) = page["workflows"]
        assert {key: value for key, value in entry.items() if key not in PAGED} == common
        for key in PAGED:
            # Each part is the next slice of itself: it starts where the page starts.
            assert len(lists[key]) == min(page["offset"], len(lists[key]) + len(entry[key])), key
            lists[key].extend(entry[key].items() if key == "agent_measures" else entry[key])
        if page["next_offset"] is None:
            break
        assert page["next_offset"] > page["offset"]
        page = page_at(page["next_offset"])
    history = lists["history"]
    assert len(history) == first["total"] == len({row["run_id"] for row in history})
    rows = [{key: value for key, value in row.items() if key != "in_window"} for row in history]
    runs = [plain for plain, row in zip(rows, history) if row["in_window"]]
    agents = dict(lists["agent_measures"])
    assert len(agents) == len(lists["agent_measures"])
    return {**page, "offset": 0, "workflows": [{**common, "runs": runs, "history": rows, "weekly": lists["weekly"],
                                                 "versions": lists["versions"], "agent_measures": agents}]}


def read(scope: MeasurementScope | None = None, *, now: datetime = NOW) -> dict[str, Any]:
    """The whole section: the table's coverage and order, with every row opened in its place."""
    rows = table(scope, now=now)
    return {**rows, "workflows": [table(scope, now=now, workflow=row["ref"])["workflows"][0]
                                  for row in rows["workflows"]]}


@pytest.fixture
def section(db):
    seed()
    return read()


def rows_by_id(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["run_id"]: row for workflow in body["workflows"] for row in workflow["runs"]}


def entry_by_ref(body: dict[str, Any], ref: str) -> dict[str, Any]:
    return next(entry for entry in body["workflows"] if entry["ref"] == ref)


def test_collecting_copy_reports_engine_counts_without_predicting_runs() -> None:
    from api.measurement_workflow_copy import summary

    lines = summary({"word": "collecting", "inputs": {"minimum": 20, "n": 7}}, {}, False)
    assert "7 of 20 comparable results; next check at 20." in lines
    assert not any("more runs" in line for line in lines)
    assert "Cost per outcome got worse." in summary(
        {"word": "revert", "reason": "cost_worse_no_gain"}, {}, False,
        [{"name": "cost_per_outcome", "call": "worse", "reason": None}])


def test_changed_early_copy_counts_one_run_in_the_singular() -> None:
    from api.measurement_workflow_copy import summary

    assert summary({"word": "changed_early", "inputs": {"k": 1}}, {}, False) == [
        "The earlier version was replaced after 1 run, before a call."]
    assert "replaced after 3 runs," in summary({"word": "changed_early", "inputs": {"k": 3}}, {}, False)[0]


@pytest.mark.parametrize("reason", ["no_shared_groups", "coverage_under_half", "kpi_unconfirmed",
                                    "cost_unknown", "no_baseline", "no_independent_quality_measure",
                                    "kpi_engine_missing"])
def test_verdict_reason_has_specific_copy(reason: str) -> None:
    from api.measurement_workflow_copy import REASON_COPY, summary

    assert summary({"word": "not_enough_data", "reason": reason}, {}, False) == [REASON_COPY[reason]]


def test_workflow_with_only_older_runs_remains_visible(db) -> None:
    seed()
    later = NOW + timedelta(days=90)
    row = entry_by_ref(table(now=later), CLOSE)
    assert row["runs"] == 0 and row["history_runs"] == 5
    close = entry_by_ref(read(now=later), CLOSE)
    assert close["runs"] == []
    assert close["history"]
    assert close["weekly"]


def test_history_and_weekly_values_use_scoped_run_records(section) -> None:
    close = entry_by_ref(section, CLOSE)
    history = {run["run_id"]: run for run in close["history"]}
    assert "close-v3-old" in history
    assert "close-unversioned" not in history
    week = next(point for point in close["weekly"] if point["start"] == "2026-10-12"
                and point["version"] == history["close-v4-b"]["version"])
    assert week["runs"] == 2
    assert week["failed"] == 1
    assert week["measures"]["gate_rounds"]["value"] == pytest.approx(1.5)
    assert week["measures"]["minutes"]["value"] == pytest.approx(12.5)
    assert week["measures"]["minutes"]["n"] == 2


def test_history_does_not_cross_selected_agent_scope(section) -> None:
    root = read(MeasurementScope("alpha", "root"))
    assert {entry["ref"] for entry in root["workflows"]} == {CLOSE}
    assert all(run["agent"]["id"] == "root" for entry in root["workflows"] for run in entry["history"])


def test_the_runs_the_engine_never_compared_are_counted_with_its_reason(section) -> None:
    # The unversioned run of this workflow is excluded by read_snapshot; the count is its dict, not a re-count.
    assert entry_by_ref(section, CLOSE)["excluded"] == {"unversioned": 1}
    assert entry_by_ref(section, INVOICE)["excluded"] == {}


def test_the_verdict_is_what_the_engine_decides_for_the_current_version(section, db) -> None:
    """The section's verdict equals ``decide`` on the same full history, at the same pinned clock."""
    from core.workflow_verdict_read import read_snapshot
    from core.workflow_verdict_rules import decide, freeze_plan
    from core.workflow_verdict_types import subject_of

    snapshot = read_snapshot(db, now=NOW, workflow_refs=[CLOSE])
    history = next(item for item in snapshot.workflows if item.ref == CLOSE)
    current = history.versions()[-1]  # version by first use, so the later one is current
    assert current == V4 and history.versions() == [V3, V4]
    subject = subject_of("workflow", CLOSE, current)
    expected = decide(history, snapshot.plans.get(subject) or freeze_plan(history, current), NOW,
                      history.successor(current))
    verdict = entry_by_ref(section, CLOSE)["verdict"]
    assert verdict == {"word": expected.word, "reason": expected.reason, "look": expected.look,
                       "inputs": dict(expected.inputs)}
    # The engine's own words for a workflow with no recorded plan or baseline, never a null standing in for one.
    assert (verdict["word"], verdict["reason"], verdict["look"]) == ("not_enough_data", "no_baseline", 0)


def test_an_unrelated_reached_record_never_reaches_the_section(section, db) -> None:
    """The section reads only the current version's record: an older version's reached verdict stays out."""
    from core.workflow_verdict_evaluator import reached_detail, write_verdicts
    from core.workflow_verdict_read import read_snapshot
    from core.workflow_verdict_rules import Evaluation, Verdict, freeze_plan
    from core.workflow_verdict_types import subject_of

    assert reached_detail(db, []) == {}  # no subjects of interest reads no records at all
    history = next(item for item in read_snapshot(db, now=NOW, workflow_refs=[CLOSE]).workflows
                   if item.ref == CLOSE)
    older = history.versions()[0]  # V3: superseded by the current version, so not this entry's verdict
    write_verdicts(db, [Evaluation(subject_of("workflow", CLOSE, older), "root", freeze_plan(history, older),
                                   Verdict("revert", "quality_fell", 3, (), {}), False)])
    db.commit()  # as the daily job's write transaction does; each read ends by rolling back
    assert reached_detail(db, [subject_of("workflow", CLOSE, older)])[
        subject_of("workflow", CLOSE, older)]["word"] == "revert"
    verdict = entry_by_ref(read(), CLOSE)["verdict"]
    assert "revert" not in json.dumps(verdict) and verdict["word"] == "not_enough_data"


def test_a_reached_verdict_is_read_from_its_record_and_never_redecided(section, db) -> None:
    """A stored keep/revert is the verdict: ``compute`` skips it, so the record is the only source."""
    from core.workflow_verdict_evaluator import write_verdicts
    from core.workflow_verdict_read import read_snapshot
    from core.workflow_verdict_rules import Evaluation, Verdict, freeze_plan
    from core.workflow_verdict_types import subject_of

    history = next(item for item in read_snapshot(db, now=NOW, workflow_refs=[CLOSE]).workflows
                   if item.ref == CLOSE)
    current = history.versions()[-1]
    subject = subject_of("workflow", CLOSE, current)
    write_verdicts(db, [Evaluation(subject, "root", freeze_plan(history, current),
                                   Verdict("keep", "quality_held", 2, (), {"baseline": V3}), False)])
    db.commit()  # as the daily job's write transaction does; each read ends by rolling back
    assert subject in read_snapshot(db, now=NOW, workflow_refs=[CLOSE]).reached
    assert entry_by_ref(read(), CLOSE)["verdict"] == {
        "word": "keep", "reason": "quality_held", "look": 2, "inputs": {"baseline": V3}}


def test_the_window_is_the_pages_current_window_and_coverage_counts_the_pages_tasks(section) -> None:
    assert section["window"] == WINDOW
    # The page's task set: every task accepted inside the window, whether or not a workflow ran it.
    # Eight of the ten sit under a run, including the failed run's accepted step and the unversioned run's.
    assert headline(section["coverage"]) == {"under_workflow": 8, "all_tasks": 10}


def test_each_workflow_is_one_entry_biggest_first_with_its_owner(section) -> None:
    assert [entry["ref"] for entry in section["workflows"]] == [CLOSE, INVOICE]
    close, invoice = section["workflows"]
    assert close["owner"] == {"id": "root", "label": "Books agent"}
    # A workflow nobody has declared measures for has no owner to name, which is not the runner.
    assert invoice["owner"] is None
    # Nothing on dev records a workflow's human name; the reference is the identity.
    assert close["name"] is None and invoice["name"] is None
    assert [row["run_id"] for row in close["runs"]] == ["close-v3-a", "close-v4-b", "close-v4-c", "close-v3-d"]


def test_a_clean_run_carries_its_date_version_agent_cost_minutes_and_one_gate_round(section) -> None:
    from tools.workflow_task_fields import version_short_hash

    row = rows_by_id(section)["close-v3-a"]
    assert row["started"] == "2026-10-07"
    assert row["version"] == version_short_hash(V3)
    assert row["agent"] == {"id": "root", "label": "Books agent"}
    assert row["minutes"] == 20.0
    assert (row["failed_step"], row["caught"], row["gate_rounds"], row["owner_measure"]) == (None, None, 1, None)
    assert row["cost"] is not None and row["cost"] > 0.0


def test_weekly_groups_versions_by_full_identity_even_when_display_hash_collides() -> None:
    from api.measurement_workflows import _weekly

    common = {"started": "2026-10-07", "version": "abc1234", "finished": True,
              "failed_step": None, "first_try": True, "corrections": 0, "gate_rounds": 1,
              "cost": None, "minutes": None, "owner_measure": None}
    rows = [dict(common, version_id="abc1234+first"), dict(common, version_id="abc1234+second")]
    result = _weekly(rows, resolve_grain("weeks", "America/Los_Angeles", now=NOW))
    assert {point["version_id"] for point in result} == {"abc1234+first", "abc1234+second"}
    assert [point["runs"] for point in result] == [1, 1]


def test_version_measures_include_recorded_numerators_and_week_uses_measurement_grain(section) -> None:
    from tools.workflow_task_fields import version_short_hash

    close = entry_by_ref(section, CLOSE)
    assert close["test_start"] == next(version["started"] for version in close["versions"] if version["id"] == V4)
    for version in close["versions"]:
        assert version["label"] == version_short_hash(version["id"])
        runs = [row for row in close["history"] if row["version_id"] == version["id"]]
        known = [row["gate_rounds"] for row in runs if row["gate_rounds"] is not None]
        assert version["measures"]["gate_rounds"]["numerator"] == sum(known)
        assert version["measures"]["gate_rounds"]["n"] == len(known)
        assert len(version["label"]) == 7
    weekly_grain = resolve_grain("weeks", "America/Los_Angeles", now=NOW)
    for point in close["weekly"]:
        assert point["start"] == weekly_grain.period_of(point["start"])


def test_a_run_the_agent_failed_names_the_step_and_says_the_agent_caught_it(section) -> None:
    rows = rows_by_id(section)
    assert (rows["close-v4-b"]["failed_step"], rows["close-v4-b"]["caught"]) == ("Gather statements", "agent_closed")
    assert rows["close-v4-b"]["gate_rounds"] == 1  # the gate step was built, then cut short: still one round
    assert rows["close-v4-b"]["minutes"] == 15.0


def test_a_record_written_before_its_step_fields_existed_still_reads(db) -> None:
    """Runs that ended before steps recorded node ids and gate fields are still stored; the section reads them."""
    from plans import run_end

    seed()
    with raw_plan_seed(db):
        # Events are append-only, so each run gets an old-shape record one second before its own: a run's
        # first record is the one read.
        rows = db.execute("SELECT id,node_id,payload_json,created_at FROM plan_node_events WHERE event=?",
                          (run_end.EVENT,)).fetchall()
        assert rows
        for row in rows:
            record = json.loads(row["payload_json"])
            record["steps"] = [{key: value for key, value in step.items()
                                if key not in {"node_ids", "gate_mode", "gate_answer"}} for step in record["steps"]]
            earlier = (datetime.fromisoformat(row["created_at"].replace("Z", "+00:00")) - timedelta(seconds=1))
            db.execute("INSERT INTO plan_node_events (id,node_id,provenance,event,payload_json,created_at) "
                       "VALUES (?,?,'test',?,?,?)",
                       (f"old-{row['id']}", row["node_id"], run_end.EVENT, json.dumps(record),
                        earlier.strftime("%Y-%m-%dT%H:%M:%S.%fZ")))
        db.commit()
    rows = rows_by_id(read())
    failed = rows["close-v4-b"]
    # The record still says which run failed and that the agent caught it; it no longer names the step
    # or the gate, because it never recorded them.
    assert (failed["caught"], failed["failed_step"], failed["gate_rounds"]) == ("agent_closed", None, None)
    assert rows["close-v3-a"]["first_try"] is True


def test_a_send_back_at_the_gate_counts_two_rounds_and_is_how_the_run_was_caught(section) -> None:
    rows = rows_by_id(section)
    assert (rows["close-v4-c"]["caught"], rows["close-v4-c"]["gate_rounds"]) == ("sent_back", 2)
    assert rows["close-v4-c"]["failed_step"] is None
    assert rows["close-v4-c"]["first_try"] is False
    assert rows["close-v4-b"]["first_try"] is False
    assert rows["close-v3-a"]["first_try"] is True


def test_a_person_correction_after_the_run_settled_reads_corrected_later(section) -> None:
    rows = rows_by_id(section)
    assert rows["close-v3-d"]["caught"] == "corrected_later"
    # A workflow with no acceptance-gate step has no rounds to report, which is not zero rounds.
    assert rows["close-v3-d"]["gate_rounds"] is None
    assert rows["close-v3-d"]["minutes"] == 30.0


def test_cost_is_the_pages_own_price_or_null_and_never_a_default(section) -> None:
    from api.measurement_model_cost import query_model_costs
    from core.cost_identity import IdentityResolver
    from core.workflow_verdict_read import history_grain
    from infra.database import get_db

    params = {"user_id": "steve", "scope_project": "all", "scope_agent": None,
              "grain": history_grain(datetime(2026, 8, 31).date(), NOW)}
    connection = get_db()
    try:
        figures = {row["task_id"]: row["dollars"] for row in query_model_costs(connection, params, IdentityResolver(connection))}
    finally:
        connection.close()
    rows = rows_by_id(section)
    assert rows["close-v3-a"]["cost"] == pytest.approx(figures["a-gather"])
    assert rows["close-v4-c"]["cost"] == pytest.approx(figures["c-gather"])
    # A call with no priced listing stays unknown; a run with no call of its own reads 0.0, not null.
    assert rows["invoice-1"]["cost"] is None
    assert rows["close-v3-d"]["cost"] == 0.0


def test_the_unversioned_run_and_the_run_outside_the_window_are_not_listed(section) -> None:
    listed = set(rows_by_id(section))
    assert "close-v3-old" not in listed and "close-unversioned" not in listed


def test_a_selected_agent_sees_only_its_own_runs(db) -> None:
    seed()
    only_billing = read(MeasurementScope("alpha", "billing"))
    assert [entry["ref"] for entry in only_billing["workflows"]] == [INVOICE]
    assert "root" not in json.dumps(only_billing)
    # The other agent's plan is out of this scope: its two untagged tasks leave the denominator too.
    assert headline(read(MeasurementScope("alpha", "root"))["coverage"]) == {"under_workflow": 7, "all_tasks": 9}


def test_empty_scope_keeps_coverage_without_reading_workflow_history(db, monkeypatch) -> None:
    from core import workflow_verdict_read

    task(db, 'plain-only', 'plan-root', created='2026-10-01T09:00:00Z')
    monkeypatch.setattr(workflow_verdict_read, 'read_snapshot', lambda *args, **kwargs: pytest.fail('no runs to read'))
    result = read()
    assert headline(result['coverage']) == {'under_workflow': 0, 'all_tasks': 1}
    assert result['workflows'] == []


def headline(coverage: dict[str, Any]) -> dict[str, int]:
    """The coverage headline alone, without its split by origin."""
    return {key: coverage[key] for key in ("under_workflow", "all_tasks")}


def test_coverage_splits_the_same_tasks_by_how_each_was_created(section, db) -> None:
    """Each origin counts its tasks and how many ran under a workflow; the rows sum to the headline.

    The section's run steps were created by ``plans.workflow_run``; its two plain tasks carry no
    creation event, so they read ``null``, never a guessed origin.
    """
    task(db, "comments-1", "plan-root", created="2026-10-10T09:00:00Z", origin="document.feedback_batch")
    task(db, "comments-2", "plan-root", created="2026-10-11T09:00:00Z", origin="document.feedback_batch")
    task(db, "review-1", "plan-root", created="2026-10-12T09:00:00Z", origin="document.review_request")
    task(db, "redo-1", "plan-root", created="2026-10-13T09:00:00Z", origin="tool.plans", follows="plain-1")
    coverage = read()["coverage"]
    origins = {(row["provenance"], row["follow_up"]): (row["all_tasks"], row["under_workflow"])
               for row in coverage["by_origin"]}
    # Every row exactly, so workflow membership credited to the wrong origin fails here, not only a sum.
    assert origins == {
        ("document.feedback_batch", False): (2, 0),
        ("document.review_request", False): (1, 0),
        ("tool.plans", True): (1, 0),
        (None, False): (2, 0),
        ("plans.workflow_run", False): (7, 7),
        ("plans.workflow_run", True): (1, 1),
    }
    assert sum(total for total, _ in origins.values()) == coverage["all_tasks"] == 14
    assert sum(under for _, under in origins.values()) == coverage["under_workflow"] == 8
    # Largest share outside workflows first, so the reader sees what holds the share down.
    outside = [row["all_tasks"] - row["under_workflow"] for row in coverage["by_origin"]]
    assert outside == sorted(outside, reverse=True)


def test_route_returns_visible_plan_target_for_worker_run(db) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import measurement
    from plans import service
    from plans.delegation import attach_spawned_thread

    db.execute("INSERT INTO threads (id,user_id,title,project_id,spawned_by,created_at,updated_at) "
               "VALUES ('worker','steve','Worker','alpha','root','t','t')")
    node = service.add_node('plan-root', kind='task', title='Delegated work',
                            acceptance_criteria='Done', db=db)
    service.transition_node(node.id, 'active', db=db)
    child = service.ensure_plan('thread', 'worker', db=db)
    attach_spawned_thread(node.id, 'worker', actor_id='root', db=db)
    live = resolve_grain('weeks', 'UTC')
    inside = (date.fromisoformat(live.latest.first) + timedelta(days=1)).isoformat()
    phase(db, 'worker-run', child.id, created=f'{inside}T09:00:00Z', ended=f'{inside}T10:00:00Z')
    step(db, 'worker-step', child.id, 'worker-run', 'gather', title='Gather statements',
         created=f'{inside}T09:10:00Z', ended=f'{inside}T10:00:00Z')
    end_run(db, 'worker-step', 'accepted')
    db.execute("INSERT INTO threads (id,user_id,title,project_id,spawned_by,created_at,updated_at) "
               "VALUES ('grandchild','steve','Nested worker','alpha','worker','t','t')")
    nested = service.add_node(child.id, kind='task', title='Nested work', acceptance_criteria='Done', db=db)
    service.transition_node(nested.id, 'active', db=db)
    grandchild = service.ensure_plan('thread', 'grandchild', db=db)
    attach_spawned_thread(nested.id, 'grandchild', actor_id='worker', db=db)
    phase(db, 'nested-run', grandchild.id, created=f'{inside}T09:00:00Z', ended=f'{inside}T10:00:00Z')
    step(db, 'nested-step', grandchild.id, 'nested-run', 'gather', title='Gather statements',
         created=f'{inside}T09:10:00Z', ended=f'{inside}T10:00:00Z')
    end_run(db, 'nested-step', 'accepted')
    db.commit()
    app = FastAPI()
    app.include_router(measurement.router)
    app.dependency_overrides[measurement.require_user] = lambda: {'id': 'steve'}
    response = TestClient(app).get(
        f'/api/measurement/workflows?project=all&agent=none&grain=weeks&timezone=UTC&workflow={CLOSE}')
    assert response.status_code == 200
    runs = {run['run_id']: run for run in response.json()['workflows'][0]['history'] if run['in_window']}
    assert runs['worker-run']['agent'] == {'id': 'worker', 'label': 'Worker'}
    assert runs['worker-run']['plan_target'] == {'thread_id': 'root', 'step_id': node.id}
    assert runs['nested-run']['agent'] == {'id': 'grandchild', 'label': 'Nested worker'}
    assert runs['nested-run']['plan_target'] == {'thread_id': 'root', 'step_id': node.id}
    # A worker without its live attachment must not navigate to a different plan.
    from plans import commitments
    assert commitments.attached_parent_node(child.id, db=db) is not None
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET state='closed' WHERE id=?", (node.id,))
    db.commit()
    response = TestClient(app).get(
        f'/api/measurement/workflows?project=all&agent=none&grain=weeks&timezone=UTC&workflow={CLOSE}')
    detached = [run for run in response.json()['workflows'][0]['history'] if run['in_window']]
    assert {run['run_id'] for run in detached} == {'worker-run', 'nested-run'}
    assert all(run['plan_target'] is None for run in detached)


def test_the_route_answers_for_the_page_parameters_and_the_live_window(db) -> None:
    """The whole route, on dates fixed against the live clock so no date can make this read differently."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import measurement

    live = resolve_grain("weeks", "UTC")
    inside = (date.fromisoformat(live.latest.first) + timedelta(days=1)).isoformat()
    in_progress = (date.fromisoformat(live.current) + timedelta(days=1)).isoformat()
    for node_id, started in (("clock-run-in", inside), ("clock-run-late", in_progress)):
        phase(db, node_id, "plan-root", created=f"{started}T09:00:00Z", ended=f"{started}T10:00:00Z")
        step(db, f"{node_id}-step", "plan-root", node_id, "gather", title="Gather statements",
             created=f"{started}T09:10:00Z", ended=f"{started}T10:00:00Z")
        end_run(db, f"{node_id}-step", "accepted")
    task(db, "clock-plain", "plan-root", created=f"{inside}T09:00:00Z")
    db.commit()

    app = FastAPI()
    app.include_router(measurement.router)
    app.dependency_overrides[measurement.require_user] = lambda: {"id": "steve"}
    response = TestClient(app).get("/api/measurement/workflows?project=all&agent=none&grain=weeks&timezone=UTC")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"definition_version", "scope", "period", "window", "coverage", "workflows",
                         "total", "offset", "next_offset"}
    assert body["definition_version"] == 1 and body["scope"] == {"project": "all", "agent": None}
    assert body["window"] == {"from": live.latest.first, "to": live.period_end(live.latest.last)}
    assert headline(body["coverage"]) == {"under_workflow": 1, "all_tasks": 2}
    assert (body["total"], body["offset"], body["next_offset"]) == (1, 0, None)
    (row,) = body["workflows"]
    assert row["ref"] == CLOSE and row["owner"] is None and row["runs"] == 1 and row["history_runs"] == 2

    # One opened workflow: its runs paged in start order, each saying whether it started in the window; no coverage.
    opened = TestClient(app).get(
        f"/api/measurement/workflows?project=all&agent=none&grain=weeks&timezone=UTC&workflow={CLOSE}").json()
    assert set(opened) == {"definition_version", "scope", "period", "window", "workflows",
                           "total", "offset", "next_offset"}
    assert (opened["total"], opened["offset"], opened["next_offset"]) == (2, 0, None)
    (entry,) = opened["workflows"]
    assert "runs" not in entry
    assert [(run["run_id"], run["in_window"]) for run in entry["history"]] == [
        ("clock-run-in", True), ("clock-run-late", False)]
    assert entry["ref"] == CLOSE and entry["owner"] is None

    # Coverage alone: the same coverage and window, no run list, and the run history is never read.
    from core import workflow_verdict_read
    from unittest.mock import patch
    with patch.object(workflow_verdict_read, "read_snapshot", side_effect=AssertionError("history read")):
        alone = TestClient(app).get(
            "/api/measurement/workflows?project=all&agent=none&grain=weeks&timezone=UTC&coverage_only=true")
    assert alone.status_code == 200
    assert alone.json() == {key: value for key, value in body.items()
                            if key not in {"workflows", "total", "offset", "next_offset"}}


def test_an_opened_workflow_ten_times_longer_reads_whole_in_pages_that_do_not_grow(db) -> None:
    """At 800 runs, ten times sdlc-process's 80, every page of the default read still fits an agent's tool.

    The opened entry's real rows are repeated to 80 and to 800 runs, with a year of weekly points, 30 versions
    and 40 agents in the window, and paged as the route pages them: every run is read exactly once, each page stays under the
    32 KB an agent's tool returns, and the largest page at 800 runs is no larger than at 80 but for the
    digits of its counts.
    """
    from api.measurement_workflows import DETAIL_PAGE, _history_page

    seed()
    (entry,) = table(workflow=CLOSE, offset=0, limit=1000)["workflows"]

    def grown(count: int, weeks: int, versions: int, agents: int) -> list[dict[str, Any]]:
        def repeat(rows: list[dict[str, Any]], size: int, key: str) -> list[dict[str, Any]]:
            return [{**rows[index % len(rows)], key: f"{rows[index % len(rows)][key]}-{index:04d}"}
                    for index in range(size)]
        history = repeat([{k: v for k, v in row.items() if k != "in_window"} for row in entry["history"]],
                         count, "run_id")
        (figures,) = entry["agent_measures"].values()
        return [{**entry, "runs": history[-5:], "history": history,
                 "weekly": repeat(entry["weekly"], weeks, "start"),
                 "versions": repeat(entry["versions"], versions, "id"),
                 "agent_measures": {f"agent-{index:04d}": figures for index in range(agents)}}]

    def largest_page(count: int) -> int:
        entries = grown(count, 52, 30, 40)
        window = frozenset(run["run_id"] for run in entries[0]["runs"])
        seen: list[str] = []
        named: list[str] = []
        sizes: list[int] = []
        offset: int | None = 0
        while offset is not None:
            page = _history_page(entries, window, offset, DETAIL_PAGE)
            sizes.append(len(json.dumps(page)))
            seen.extend(run["run_id"] for run in page["workflows"][0]["history"])
            named.extend(page["workflows"][0]["agent_measures"])
            assert page["total"] == count
            offset = page["next_offset"]
        assert seen == [run["run_id"] for run in entries[0]["history"]]
        assert named == sorted(entries[0]["agent_measures"])
        return max(sizes)

    small, large = largest_page(80), largest_page(800)
    assert large < 32_768 and large - small <= 4


def test_the_coverage_headline_is_the_share_series_summed_over_its_window(db, monkeypatch) -> None:
    """The headline and the ``under_workflow_pct`` series are one read of one rule.

    The series is asked through its own route, on the same page grain and scope, and its rows for
    the window's periods add up to the section's own ``coverage``, so a correction to what counts as
    running under a workflow can only ever move the two together.
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import measurement

    monkeypatch.setattr("core.measurement_scope._now", lambda: NOW)
    seed()
    section = read()

    app = FastAPI()
    app.include_router(measurement.router)
    app.dependency_overrides[measurement.require_user] = lambda: {"id": "steve"}
    body = TestClient(app).get(
        "/api/measurement/series?ids=under_workflow_pct&project=all&agent=none&grain=weeks&timezone=UTC"
    ).json()

    window = resolve_grain("weeks", "UTC", now=NOW).latest
    rows = {row["period"]: row for row in body["rows"] if row["period"] in window.periods}
    assert headline(section["coverage"]) == {"under_workflow": 8, "all_tasks": 10}
    assert sorted(period for period, row in rows.items() if row["n"]) == ["2026-10-05", "2026-10-12"]
    assert sum(row["n"] for row in rows.values()) == section["coverage"]["all_tasks"]
    assert sum((row["raw_value"] or 0) * row["n"] for row in rows.values()) == pytest.approx(
        section["coverage"]["under_workflow"])


def test_a_helpers_step_is_no_run_and_coverage_is_unchanged(db, monkeypatch) -> None:
    """A step another agent took for a run sits at the top of that agent's plan, under no parent.

    The run sits under a plain phase, as the agent tool path makes it. The step does not add a run. Coverage
    counts the person's finished pieces, which a delegated agent's tasks are not (``outcome_ctes`` leaves
    out spawned threads' plans), so the headline and the ``under_workflow_pct`` series stay as they were.
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api import measurement
    from core.workflow_builtin_operands import scoped_runs
    from infra.database import get_db

    monkeypatch.setattr("core.measurement_scope._now", lambda: NOW)
    seed()
    connection = get_db()
    try:
        with raw_plan_seed(connection):
            connection.execute("INSERT INTO plan_nodes (id,plan_id,order_key,kind,title,acceptance_criteria,state,"
                               "commitment_id,requirements_revision,revision,created_at,updated_at) VALUES ('close-work',"
                               "'plan-root',0,'phase','Month-end close','Done','active','close-work',1,1,'t','t')")
            connection.execute("UPDATE plan_nodes SET parent_id='close-work' WHERE id='close-v3-a'")
        connection.commit()
    finally:
        connection.close()
    before = read()
    connection = get_db()
    try:
        thread(connection, "helper", title="Helper")
        with raw_plan_seed(connection):
            connection.execute("INSERT INTO plans (id,owner_kind,owner_id,parent_plan_id,state,revision,created_at,"
                               "updated_at) VALUES ('plan-helper','thread','helper','plan-root','active',1,'t','t')")
            connection.execute("UPDATE plan_nodes SET spawned_thread_id='helper' WHERE id='a-gather'")
            connection.execute("INSERT INTO plan_node_events (id,node_id,provenance,event,payload_json,created_at) "
                               "VALUES ('attach-helper','a-gather','test','spawned_thread_attached',"
                               "'{\"child_plan_id\":\"plan-helper\"}','2026-10-07T09:15:00Z')")
        step(connection, "helper-gather", "plan-helper", None, "gather", title="Gather statements",
             created="2026-10-08T09:00:00Z", ended="2026-10-08T09:30:00Z")
        connection.commit()
        # The built-in operands' membership puts the step in the run it serves, not in a run of its own.
        scoped = scoped_runs(connection, "steve", MeasurementScope("all", None))
    finally:
        connection.close()
    after = read()
    assert _decided(scoped, ["helper-gather"]) == {"helper-gather": (False, "close-v3-a")}

    app = FastAPI()
    app.include_router(measurement.router)
    app.dependency_overrides[measurement.require_user] = lambda: {"id": "steve"}
    body = TestClient(app).get(
        "/api/measurement/series?ids=under_workflow_pct&project=all&agent=none&grain=weeks&timezone=UTC"
    ).json()
    window = resolve_grain("weeks", "UTC", now=NOW).latest
    rows = [row for row in body["rows"] if row["period"] in window.periods]

    assert headline(before["coverage"]) == headline(after["coverage"]) == {"under_workflow": 8, "all_tasks": 10}
    assert sum((row["raw_value"] or 0) * row["n"] for row in rows) == pytest.approx(8)
    assert entry_by_ref(after, CLOSE)["runs"] == entry_by_ref(before, CLOSE)["runs"]


def _decided(read: tuple, nodes: list[str]) -> dict[str, tuple[bool, str]]:
    """For each node: whether ``run_roots`` made it a run, and the run ``workflow_run_of`` gives it."""
    from core.correction_attribution import run_parents, workflow_run_of

    rows, roots = read
    parents = run_parents(rows)
    root_ids = frozenset(str(row["id"]) for row in roots)
    return {node: (node in root_ids, workflow_run_of(node, parents, root_ids)) for node in nodes}


def _wider_roots(rows) -> set[str]:
    """A stricter run rule than ``run_roots``: it also walks every ancestor of the follow-up source, and
    crosses every delegation whatever workflow the delegating step carries.

    Not a rule the product has. It stands for any later rule that follows a row's links further than
    today's, which the bounded read must still answer as the whole-scope read does.
    """
    by_id = {str(row["id"]): row for row in rows}

    def carries(start: str | None, workflow: str) -> bool:
        seen: set[str] = set()
        while start in by_id and start not in seen:
            if by_id[start]["workflow_ref"] == workflow:
                return True
            seen.add(start)
            start = by_id[start]["parent_id"] or by_id[start]["served_step"]
        return False

    return {node for node, row in by_id.items() if row["workflow_ref"]
            and not carries(row["parent_id"] or row["served_step"], row["workflow_ref"])
            and not carries(row["follow_up_of"], row["workflow_ref"])}


def test_the_runs_above_some_tasks_are_read_without_the_rest_of_the_scope(db) -> None:
    """``scoped_runs(above=...)`` reads only what is reachable from the named tasks and decides it alike.

    Each task gets the run the whole-scope read gives it, and the read holds those tasks and the nodes
    their rows link to, so it does not grow with the scope's other history. The continued phase is the
    case only the follow-up link decides: it carries the workflow of the run it follows, which sits on
    no chain above its step, so it must not be taken for a run.
    """
    from core.correction_attribution import NOT_IN_WORKFLOW
    from core.workflow_builtin_operands import scoped_runs
    from infra.database import get_db

    seed()
    connection = get_db()
    try:
        phase(connection, "close-v3-a-continued", "plan-root", created="2026-10-08T09:00:00Z")
        with raw_plan_seed(connection):
            connection.execute("UPDATE plan_nodes SET follow_up_of='close-v3-a' WHERE id='close-v3-a-continued'")
        step(connection, "cont-gather", "plan-root", "close-v3-a-continued", "gather", title="Gather statements",
             created="2026-10-08T09:10:00Z", ended="2026-10-08T09:30:00Z")
        connection.commit()
        tasks = ["a-gather", "c-reconcile-2", "cont-gather", "plain-1"]
        scope = MeasurementScope("all", None)
        whole = scoped_runs(connection, "steve", scope)
        above = scoped_runs(connection, "steve", scope, above=tasks)
    finally:
        connection.close()

    returned = sorted(str(row["id"]) for row in above[0])
    runs = {node: run for node, (_, run) in _decided(whole, tasks).items()}
    assert _decided(above, returned) == _decided(whole, returned)
    assert runs["a-gather"] == "close-v3-a" and runs["c-reconcile-2"] == "close-v4-c"
    assert runs["plain-1"] == NOT_IN_WORKFLOW
    assert runs["cont-gather"] != "close-v3-a-continued"
    assert returned == sorted([
        "a-gather", "close-v3-a", "c-reconcile-2", "c-reconcile", "close-v4-c",
        "cont-gather", "close-v3-a-continued", "plain-1"])
    assert len(whole[0]) > len(above[0])


def test_every_node_the_bounded_read_returns_is_decided_as_the_whole_scope_decides_it(db) -> None:
    """Over many plan shapes, no rule that follows a row's links can tell the two reads apart.

    Each forest hangs nodes under earlier ones, lets any node follow up any earlier one (so follow-ups
    chain, and a source can sit under another branch), starts some at the top of a helper's plan that an
    earlier node delegated (a step may delegate again, so an older plan loses its link) and gives some a
    workflow. For every node the
    bounded read returns, ``run_roots`` and ``workflow_run_of`` answer as they do on the whole scope,
    and so does a rule that walks further along the same links than ``run_roots`` does today.
    """
    import random

    from core.workflow_builtin_operands import scoped_runs
    from infra.database import get_db

    seed()
    connection = get_db()
    try:
        asked_by_forest = []
        for forest in range(12):
            rng = random.Random(forest)
            made: list[str] = []
            plan_of: dict[str, str] = {}
            with raw_plan_seed(connection):
                for index in range(30):
                    node = f"forest-{forest}-{index}"
                    parent = rng.choice(made) if made and rng.random() < 0.7 else None
                    follows = rng.choice(made) if made and rng.random() < 0.35 else None
                    workflow = rng.choice([CLOSE, INVOICE]) if rng.random() < 0.4 else None
                    # Some top-level nodes start a helper's plan, delegated from an earlier node.
                    delegated = parent is None and made and rng.random() < 0.4
                    plan_id = f"plan-{node}" if delegated else "plan-root"
                    if delegated:
                        by = rng.choice(made)
                        thread(connection, f"helper-{node}", title="Helper")
                        connection.execute(
                            "INSERT INTO plans (id,owner_kind,owner_id,parent_plan_id,state,revision,created_at,"
                            "updated_at) VALUES (?,'thread',?,?,'active',1,'t','t')",
                            (plan_id, f"helper-{node}", plan_of[by]))
                        connection.execute("UPDATE plan_nodes SET spawned_thread_id=? WHERE id=?",
                                           (f"helper-{node}", by))
                        connection.execute(
                            "INSERT INTO plan_node_events (id,node_id,provenance,event,payload_json,created_at) "
                            "VALUES (?,?,'test','spawned_thread_attached',?,'t')",
                            (f"attach-{node}", by, json.dumps({"child_plan_id": plan_id})))
                    connection.execute(
                        "INSERT INTO plan_nodes (id,plan_id,parent_id,follow_up_of,order_key,kind,title,"
                        "acceptance_criteria,state,size,workflow_ref,workflow_version,commitment_id,"
                        "requirements_revision,revision,created_at,updated_at) "
                        "VALUES (?,?,?,?,?,'task','A node','Check','accepted','M',?,?,?,1,1,'t','t')",
                        (node, plan_of[parent] if parent else plan_id, parent, follows, index, workflow,
                         V3 if workflow else None, node))
                    plan_of[node] = plan_of[parent] if parent else plan_id
                    made.append(node)
            asked_by_forest.append(rng.sample(made, 5))
        connection.commit()
        scope = MeasurementScope("all", None)
        whole = scoped_runs(connection, "steve", scope)
        bounded = [scoped_runs(connection, "steve", scope, above=asked) for asked in asked_by_forest]
    finally:
        connection.close()

    wider_whole = _wider_roots(whole[0])
    for asked, above in zip(asked_by_forest, bounded):
        returned = sorted(str(row["id"]) for row in above[0])
        assert set(asked) <= set(returned) and len(returned) < 30
        assert _decided(above, returned) == _decided(whole, returned)
        assert _wider_roots(above[0]) == wider_whole & set(returned)
        # The read closes over every link its rows carry, the delegation included.
        assert {row[link] for row in above[0] for link in ("parent_id", "follow_up_of", "served_step")} - {None} \
            <= set(returned)
    assert sum(1 for above in bounded for row in above[0] if row["served_step"]) >= 5
