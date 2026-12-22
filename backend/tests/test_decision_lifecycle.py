"""The decision queue's lifecycle invariant.

**Every counted queue item is actionable, and one bad row can never starve a
later decision.**

A decision is first-class user attention, but it cannot outlive the thing its
answer settles. Only a plan's owner authors its decisions, so the agent that
asked is always the owning plan's thread. Exactly one rule decides survival:

* the **owning plan** going away — its owner thread archived or purged, the plan
  archived, or the decision's source node archived — withdraws the question,
  because there is nowhere left for the answer to land;
* any other thread finishing, such as the parent that reviewed and raised the
  question, changes nothing: the user still owes an answer and it still lands on
  the plan (PRD-PLANS E4, "never strand").

Red at `2706b37a`: nothing reconciles queue membership with the plan, so three
of those four states are offered and then refused with no explanation, and a
stranded head permanently hides a live decision behind it.
"""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from plans import decision_lifecycle, service
from prompts import plan_wakes
from tests.test_attention_queue import (  # noqa: F401 - shared fixtures
    _mid,
    _seed,
    db,
    queue_for,
    raise_decision,
)
from tests.test_attention_queue_api import _DbProxy, _immediate
from tests.plan_writer_authorizer import raw_plan_seed


def _client(db, monkeypatch, user_id: str = "user-1") -> TestClient:
    """One app carrying both routers, so a journey needs no second fixture."""
    from api import attention as api_attention
    from api import plans as api_plans

    for module in (api_attention, api_plans):
        monkeypatch.setattr(module, "get_db", lambda: _DbProxy(db))
        monkeypatch.setattr(module, "run_in_db", _immediate)
    app = FastAPI()
    app.include_router(api_attention.router)
    app.include_router(api_plans.router)
    app.dependency_overrides[api_attention.require_user] = lambda: {"id": user_id}
    app.dependency_overrides[api_plans.require_user] = lambda: {
        "id": user_id, "token_kind": "session",
    }
    return TestClient(app)


def _queue(client) -> dict:
    response = client.get("/api/attention/queue")
    assert response.status_code == 200, response.text
    return response.json()


def _answer(client, decision, revision_offset: int = 0):
    return client.post(
        f"/api/plans/decisions/{decision['id']}/answer",
        json={
            "option_id": "A",
            "expected_revision": decision["revision"] + revision_offset,
            "mutation_id": f"answer-{decision['id']}-{revision_offset}",
        },
    )


def _metadata(db, decision_id: str) -> dict:
    row = db.execute(
        """SELECT metadata FROM artifact_identities
           WHERE integration='local' AND type='plan-decision' AND external_id=?""",
        (decision_id,),
    ).fetchone()
    return json.loads(row["metadata"])


def _state(db, decision_id: str) -> str:
    return _metadata(db, decision_id)["plan_decision"]["state"]


def _attention_state(db, decision_id: str):
    return _metadata(db, decision_id).get("attention_state")


def _node_state(db, node_id: str) -> str:
    return db.execute(
        "SELECT state FROM plan_nodes WHERE id=?", (node_id,),
    ).fetchone()["state"]


def _archive(db, thread_id: str) -> None:
    from core import thread_lifecycle
    from infra.database import write_transaction

    db.commit()
    with write_transaction(db, scope="archive"):
        thread_lifecycle.set_user_archive_state(db, thread_id, archived=True)


# --- 1. the promise that must keep working -----------------------------------


def test_the_reviewing_parent_finishing_leaves_the_question_answerable(
    db, monkeypatch,
):
    """PRD-PLANS E4 under single-owner plans.

    `child` asks in its own plan; `root`, which spawned it, reviewed and raised
    the question. Archiving `root` withdraws only decisions on plans `root`
    owns, so the user still owes this answer and it still lands on `child`'s plan.
    """
    decision = raise_decision(db, "child", "child")

    _archive(db, "root")

    assert _state(db, decision["id"]) == "raised"
    client = _client(db, monkeypatch)
    assert _queue(client)["count"] == 1
    assert _answer(client, decision).status_code == 200
    assert _state(db, decision["id"]) == "answered"


# --- 2. withdrawal at archive time (write side) ------------------------------


def test_archiving_the_owning_thread_withdraws_its_outstanding_decisions(
    db, monkeypatch,
):
    decision = raise_decision(db, "child", "child")
    assert _state(db, decision["id"]) == "raised"

    _archive(db, "child")

    assert _state(db, decision["id"]) == "invalidated"
    assert _attention_state(db, decision["id"]) != "raised"
    assert _node_state(db, decision["node_id"]) == "closed"
    assert _queue(_client(db, monkeypatch))["count"] == 0


def test_nothing_can_make_the_withdrawal_close_refuse(db):
    """Withdrawal closes through ``closure.close_node``, whose guards refuse a
    node with open children or a live worker. Neither can exist on an open
    question's review node, so archiving its owner never fails. The dependent's
    edge, which the node may hold, is released as any close releases it.
    """
    from plans import dependencies
    from plans.boundary import PlanActor, mutate

    decision = raise_decision(db, "child", "child")
    review = service._node_row(db, decision["node_id"])
    later = service.add_node(
        decision["plan_id"], kind="task", title="After the answer",
        acceptance_criteria="DOD", db=db,
    )
    dependencies.add_dependency(later.id, review["id"], db=db)
    db.commit()

    with pytest.raises(service.PlanInputError, match="leaves"):
        service.add_node(
            decision["plan_id"], kind="task", title="Under the question",
            acceptance_criteria="DOD", parent_id=review["id"], db=db,
        )
    with pytest.raises(service.PlanInputError, match="decision awaiting the user"):
        mutate(
            decision["plan_id"], "attach_spawned_thread",
            {"node_id": review["id"], "expected_revision": review["revision"],
             "spawned_thread_id": "grandchild"},
            actor=PlanActor("child", "user-1", "project-1"),
            provenance="test", mutation_id=_mid(), db=db,
        )
    db.rollback()

    _archive(db, "child")

    assert _node_state(db, review["id"]) == "closed"
    assert not db.execute(
        "SELECT 1 FROM plan_node_dependencies WHERE depends_on_node_id=?",
        (review["id"],),
    ).fetchone()


def test_withdrawal_preserves_the_audit_trail_and_bumps_the_revision(db):
    decision = raise_decision(db, "child", "child")

    _archive(db, "child")

    body = _metadata(db, decision["id"])["plan_decision"]
    assert body["revision"] == decision["revision"] + 1
    events = [
        row["event"] for row in db.execute(
            "SELECT event FROM plan_node_events WHERE node_id=? ORDER BY rowid",
            (decision["node_id"],),
        ).fetchall()
    ]
    # The whole history survives; withdrawal appends, never rewrites.
    for expected in ("decision_drafted", "decision_parent_reviewed",
                     "decision_raised", "decision_invalidated"):
        assert expected in events


def test_purging_the_owning_thread_also_withdraws(db):
    from core import thread_lifecycle

    decision = raise_decision(db, "child", "child")
    plan_id = decision["plan_id"]
    assert plan_id

    _archive(db, "child")

    assert _state(db, decision["id"]) == "invalidated"


def test_a_draft_that_never_reached_the_user_is_withdrawn_too(db):
    """It holds a queue place the moment it is raised; settle it terminally now."""
    from plans import decisions
    from plans.boundary import PlanActor

    plan = service.ensure_plan("thread", "child", db=db)
    node = service.add_node(
        plan.id, kind="task", title="Work", acceptance_criteria="DOD", db=db,
    )
    db.commit()
    drafted = decisions.draft(
        plan.id, source_node_id=node.id, mutation_id=_mid(),
        actor=PlanActor("child", "user-1", "project-1"), provenance="p", db=db,
        title="Never raised", context="c", tradeoff="t", recommendation="A",
        rationale="r", other_enabled=True,
        options=[{"id": "A", "label": "One", "detail": ""},
                 {"id": "B", "label": "Two", "detail": ""}],
    ).result["decision"]
    db.commit()

    _archive(db, "child")

    assert _state(db, drafted["id"]) == "invalidated"


def test_withdrawal_is_idempotent(db):
    decision = raise_decision(db, "child", "child")

    _archive(db, "child")
    first = _state(db, decision["id"])
    _archive(db, "child")

    assert first == "invalidated"
    assert _state(db, decision["id"]) == "invalidated"


def test_an_already_answered_decision_is_not_reopened_by_archival(db, monkeypatch):
    decision = raise_decision(db, "child", "child")
    client = _client(db, monkeypatch)
    assert _answer(client, decision).status_code == 200

    _archive(db, "child")

    assert _state(db, decision["id"]) == "answered"
    assert _node_state(db, decision["node_id"]) == "accepted"


# --- 2b. withdrawal when the source task closes (#2651) -----------------------


def _close_source(db, decision) -> None:
    from plans import closure

    closure.close_node(
        decision["source_node_id"], reason="Not needed", actor_id="child",
        provenance="test", db=db,
    )
    db.commit()


def _draft(db, thread_id: str = "child") -> dict:
    from plans import decisions
    from plans.boundary import PlanActor

    plan = service.ensure_plan("thread", thread_id, db=db)
    node = service.add_node(
        plan.id, kind="task", title="Work", acceptance_criteria="DOD", db=db,
    )
    db.commit()
    drafted = decisions.draft(
        plan.id, source_node_id=node.id, mutation_id=_mid(),
        actor=PlanActor(thread_id, "user-1", "project-1"), provenance="p", db=db,
        title="Never raised", context="c", tradeoff="t", recommendation="A",
        rationale="r", other_enabled=True,
        options=[{"id": "A", "label": "One", "detail": ""},
                 {"id": "B", "label": "Two", "detail": ""}],
    ).result["decision"]
    db.commit()
    return drafted


def test_closing_the_source_task_withdraws_its_raised_question(db, monkeypatch):
    decision = raise_decision(db, "child", "child")

    _close_source(db, decision)

    assert _state(db, decision["id"]) == "invalidated"
    assert _attention_state(db, decision["id"]) != "raised"
    assert _node_state(db, decision["node_id"]) == "closed"
    assert _queue(_client(db, monkeypatch))["count"] == 0


def test_closing_the_source_task_withdraws_a_draft_the_parent_never_saw(db):
    """The #2453 probe's case: the draft and its user-assigned review node were
    left behind, and no actor could withdraw them."""
    drafted = _draft(db)

    _close_source(db, drafted)

    assert _state(db, drafted["id"]) == "invalidated"
    assert _node_state(db, drafted["node_id"]) == "closed"


def test_closing_one_task_leaves_another_tasks_question_alone(db):
    kept = raise_decision(db, "child", "child", title="KEPT")
    closed = raise_decision(db, "child", "child", title="CLOSED")

    _close_source(db, closed)

    assert _state(db, closed["id"]) == "invalidated"
    assert _state(db, kept["id"]) == "raised"


def test_a_failed_source_task_keeps_its_question_answerable(db, monkeypatch):
    """Failed work is still work: a rejected step's worker is revising it, and
    the answer still lands for it."""
    decision = raise_decision(db, "child", "child")
    service.transition_node(decision["source_node_id"], "active", db=db)
    service.transition_node(decision["source_node_id"], "failed", db=db)
    db.commit()

    assert _state(db, decision["id"]) == "raised"
    assert _answer(_client(db, monkeypatch), decision).status_code == 200


def _strand(db, monkeypatch, decision) -> None:
    """Close the source the way dev did before #2651, leaving the question open."""
    from plans import decision_lifecycle

    monkeypatch.setattr(
        decision_lifecycle, "withdraw_for_closed_source", lambda *a, **k: 0,
    )
    _close_source(db, decision)
    monkeypatch.undo()


def test_a_question_stranded_before_the_fix_can_still_be_withdrawn(db, monkeypatch):
    from plans import decisions
    from plans.boundary import PlanActor

    drafted = _draft(db)
    _strand(db, monkeypatch, drafted)
    assert _state(db, drafted["id"]) == "draft"

    decisions.invalidate(
        drafted["id"], expected_revision=drafted["revision"], mutation_id=_mid(),
        actor=PlanActor("child", "user-1", "project-1"), provenance="p", db=db,
    )
    db.commit()

    assert _state(db, drafted["id"]) == "invalidated"
    assert _node_state(db, drafted["node_id"]) == "closed"


def test_changing_a_question_on_a_closed_task_names_the_real_cause(db, monkeypatch):
    """Not 'outside the current actor scope': the author is in scope."""
    from plans import decisions
    from plans.boundary import PlanActor

    drafted = _draft(db)
    _strand(db, monkeypatch, drafted)

    with pytest.raises(service.PlanError, match="no longer open work"):
        decisions.update(
            drafted["id"], expected_revision=drafted["revision"],
            mutation_id=_mid(), actor=PlanActor("child", "user-1", "project-1"),
            provenance="p", db=db, title="Changed",
        )


# --- 2d. the agent that asked is told, and its parent reads it (#3504) -------


# The wake's own event type, spelled out here so a missing one reads as none.
_WITHDRAWN_EVENT = "plan.decision_withdrawn"


def _owner_wakes(db, thread_id: str) -> list[dict]:
    """Every withdrawn-decision wake in one thread's own FIFO, in arrival order."""
    rows = db.execute(
        "SELECT id, thread_id, content, metadata FROM messages"
        " WHERE thread_id=? AND json_extract(metadata,'$.event_type')=? ORDER BY rowid",
        (thread_id, _WITHDRAWN_EVENT),
    ).fetchall()
    return [dict(row) for row in rows]


# The parent's digest row for a worker's withdrawn question.
_PARENT_NOTICE = "plan.child_decision_withdrawn"


def _delegate(db, parent: str = "root", worker: str = "child"):
    """The parent holds an open delegated step naming the worker: a live delegation."""
    from plans import mutations

    plan = service.ensure_plan("thread", parent, db=db)
    step = service.add_node(
        plan.id, kind="task", title=f"Delegate to {worker}",
        acceptance_criteria="Reviewed", spawn_kind="claude-code", db=db,
    )
    service.transition_node(step.id, "active", db=db)
    service.ensure_plan("thread", worker, db=db)
    mutations.attach_spawned_thread(step.id, worker, db=db)
    db.commit()
    return step


def _parent_notices(db, thread_id: str = "root") -> list[dict]:
    """The withdrawn-question digest rows on one thread's plan, oldest first."""
    rows = db.execute(
        """SELECT journal.summary, journal.details_json, journal.actor_thread_id
             FROM context_change_journal AS journal JOIN plans ON plans.id=journal.object_id
            WHERE journal.object_kind='plan' AND journal.change_kind=?
              AND plans.owner_kind='thread' AND plans.owner_id=? ORDER BY journal.seq""",
        (_PARENT_NOTICE, thread_id),
    ).fetchall()
    return [dict(row) for row in rows]


def _mark_done(client, db, decision):
    """The exact request the pane's Mark done posts for a decision's own task."""
    source = db.execute(
        "SELECT plan_id, revision FROM plan_nodes WHERE id=?",
        (decision["source_node_id"],),
    ).fetchone()
    return client.post(
        f"/api/plans/{source['plan_id']}/mutations",
        json={
            "operation": "mark_done", "mutation_id": _mid(),
            "params": {
                "node_id": decision["source_node_id"],
                "expected_revision": source["revision"],
                "evidence": "Marked done by the user.",
            },
        },
    )


def test_closing_the_source_task_tells_the_agent_that_asked_the_question(db):
    """The close reports the task; only this wake says the question went away."""
    decision = raise_decision(db, "child", "child")

    _close_source(db, decision)

    wakes = _owner_wakes(db, "child")
    assert len(wakes) == 1
    metadata = json.loads(wakes[0]["metadata"])
    assert metadata["event_type"] == _WITHDRAWN_EVENT
    # The person's line leads with the verdict and names the question, so two
    # withdrawals read apart and a cut-short line still says what happened.
    assert metadata["summary"] == "Decision withdrawn: “" + decision["title"] + "”"
    # The whole input: the news and nothing else. It is written before the close
    # frees its slot and starts the next task, so it carries no next-work block.
    assert wakes[0]["content"] == plan_wakes.WAKE_DECISION_WITHDRAWN.format(
        decision_title=decision["title"], source_title="Work in child",
    )


def test_the_parent_that_raised_a_workers_question_reads_it_in_its_digest(db):
    """A worker asks and its parent reviews and raises (``decision_authz.require_reviewer``).
    The parent hears the question is gone where it hears that question's answer: one
    digest row on its own plan, never an input of its own. The worker, whose plan the
    answer would have landed on, is the one woken."""
    _delegate(db)
    decision = raise_decision(db, "child", "child")

    _close_source(db, decision)

    assert len(_owner_wakes(db, "child")) == 1
    assert _owner_wakes(db, "root") == []
    (told,) = _parent_notices(db)
    assert told["summary"] == (
        f"Decision withdrawn for delegated work: {decision['title']}"
        " — The task this decision was about was closed"
    )
    assert told["actor_thread_id"] == "child"
    assert json.loads(told["details_json"]) == {
        "reason": decision_lifecycle.SOURCE_CLOSED, "decision_id": decision["id"],
        "node_id": decision["node_id"], "child_plan_id": decision["plan_id"],
        "worker_thread_id": "child", "source_event_id": json.loads(told["details_json"])["source_event_id"],
    }

    # The same withdrawal again: nothing is left open to withdraw, so nothing is told again.
    assert decision_lifecycle.withdraw_for_closed_source(
        db, decision["source_node_id"], service.CLOSED,
        actor_id="child", provenance="test",
    ) == 0
    db.commit()
    assert len(_parent_notices(db)) == 1 and len(_owner_wakes(db, "child")) == 1


def test_a_parent_that_closed_the_workers_task_itself_still_reads_the_question_went(db):
    """A close reports the task, never the question. The parent's own act lands as a
    receipt in its transcript, as every plan notice it caused does."""
    from plans import closure

    _delegate(db)
    decision = raise_decision(db, "child", "child")

    closure.close_node(
        decision["source_node_id"], reason="Not needed", actor_id="root",
        provenance="test", db=db,
    )
    db.commit()

    receipts = db.execute(
        "SELECT content FROM messages WHERE thread_id='root' AND id LIKE 'plan-event:%'"
        " AND json_extract(metadata,'$.event_type')=?", (_PARENT_NOTICE,),
    ).fetchall()
    assert len(receipts) == 1
    assert receipts[0]["content"].startswith("Decision withdrawn for delegated work: ")
    assert _owner_wakes(db, "root") == []


def test_the_parent_reads_that_the_person_closed_the_task(db):
    """Every parent notice marks the person's own act; this one does too."""
    from plans import closure

    _delegate(db)
    decision = raise_decision(db, "child", "child")

    closure.close_node(
        decision["source_node_id"], reason="Not needed", actor_id="user:user-1",
        provenance="test", db=db,
    )
    db.commit()

    (told,) = _parent_notices(db)
    assert told["summary"].startswith(
        f"Decision withdrawn for delegated work by user: {decision['title']} \u2014 "
    )
    assert len(_owner_wakes(db, "child")) == 1


def _fence_the_worker(db) -> None:
    """Move the worker to a Local only project its parent is fenced from."""
    db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('secret','Secret','t','t')")
    db.execute("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('secret',1)")
    db.execute("UPDATE threads SET project_id='secret' WHERE id='child'")
    db.execute("UPDATE threads SET project_id=NULL WHERE id='root'")
    db.execute(
        "INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES ('corsia_agent_thread_id',?,'t')",
        (json.dumps({"session_id": "root"}),),
    )
    db.commit()


def test_a_fenced_parent_reads_none_of_the_workers_text(db):
    """The worker's project is Local only and fenced from its parent: nothing written
    to the parent carries the worker's titles, and the ids it can act on are kept."""
    from infra.project_fence import WITHHELD_LOCAL_ONLY

    _delegate(db)
    decision = raise_decision(db, "child", "child", title="SECRET QUESTION")
    _fence_the_worker(db)
    before = db.execute("SELECT COALESCE(MAX(rowid),0) FROM messages WHERE thread_id='root'").fetchone()[0]
    journal = db.execute("SELECT COALESCE(MAX(seq),0) FROM context_change_journal").fetchone()[0]

    _close_source(db, decision)

    (told,) = _parent_notices(db)
    assert told["summary"] == WITHHELD_LOCAL_ONLY
    details = json.loads(told["details_json"])
    assert details["reason"] == WITHHELD_LOCAL_ONLY
    assert details["decision_id"] == decision["id"] and details["worker_thread_id"] == "child"
    # Everything this close wrote where the parent reads: its plan's digest rows and its inputs.
    parent_plan = service.ensure_plan("thread", "root", db=db).id
    written = [
        *(str(tuple(row)) for row in db.execute(
            "SELECT summary, details_json FROM context_change_journal WHERE seq>? AND object_id=?",
            (journal, parent_plan))),
        *(str(tuple(row)) for row in db.execute(
            "SELECT content, metadata FROM messages WHERE thread_id='root' AND rowid>?", (before,))),
    ]
    assert written
    for stored in written:
        assert "SECRET QUESTION" not in stored and "Work in child" not in stored
    # The worker's own input is its own plan's text: nothing is withheld from it.
    assert "SECRET QUESTION" in _owner_wakes(db, "child")[0]["content"]


def test_a_spawner_that_holds_no_step_for_the_worker_is_not_told(db):
    """Spawned by root but never attached to one of its steps: root reads none of this
    worker's news, not its drafts and not its answers, and so not this either."""
    service.ensure_plan("thread", "root", db=db)
    db.commit()
    decision = raise_decision(db, "child", "child")

    _close_source(db, decision)

    assert len(_owner_wakes(db, "child")) == 1
    assert _parent_notices(db) == [] and _owner_wakes(db, "root") == []


def test_a_paused_parent_still_gets_its_digest_row(db):
    """A digest row starts no Turn, so the parent's own pause has nothing to hold back."""
    from plans import boundary
    from plans.boundary import PlanActor

    step = _delegate(db)
    decision = raise_decision(db, "child", "child")
    boundary.mutate(
        step.plan_id, "pause", {"expected_revision": service._plan_row(db, step.plan_id)["revision"]},
        actor=PlanActor(None, "user-1", None, kind="user"), provenance="api.plans.pause",
        mutation_id=_mid(), db=db,
    )
    db.commit()

    _close_source(db, decision)

    assert len(_parent_notices(db)) == 1 and _owner_wakes(db, "root") == []


@pytest.mark.parametrize("how", ["wont_do", "mark_done", "owner_archived", "step_settled"])
def test_only_a_closed_source_tells_the_parent(db, monkeypatch, how):
    """Every other withdrawal writes the event it wrote before, and no digest row.

    A parent settling its delegated step is one of them: that settles the worker's
    assignment, which withdraws the worker's questions on its own path.
    """
    from plans import mutations

    step = _delegate(db)
    decision = raise_decision(db, "child", "child")
    client = _client(db, monkeypatch)

    if how == "wont_do":
        assert _wont_do(client, db, decision).status_code == 200
    elif how == "mark_done":
        assert _mark_done(client, db, decision).status_code == 200
    elif how == "step_settled":
        mutations.fail_node(step.id, actor_id="root", db=db)
    else:
        _archive(db, "child")
    db.commit()

    assert _state(db, decision["id"]) == "invalidated"
    assert _parent_notices(db) == []
    payload = db.execute(
        "SELECT payload_json FROM plan_node_events WHERE node_id=? AND event='decision_invalidated'",
        (decision["node_id"],),
    ).fetchone()[0]
    assert list(json.loads(payload)) == ["reason"]


def test_root_work_is_told_once(db):
    """Root work reviews and raises its own question: one thread, one input."""
    decision = raise_decision(db, "root", "root")

    from plans import closure

    closure.close_node(
        decision["source_node_id"], reason="Not needed", actor_id="root",
        provenance="test", db=db,
    )
    db.commit()

    assert len(_owner_wakes(db, "root")) == 1
    assert _owner_wakes(db, "child") == []


@pytest.mark.parametrize("reviewed", [False, True])
def test_a_question_the_person_never_saw_sends_no_wake(db, reviewed):
    """The notice says the person no longer sees the question. A draft, reviewed
    or not, never reached their queue, so its withdrawal reports nothing gone."""
    from plans import decisions
    from tests.test_attention_queue import _actor

    service.ensure_plan("thread", "root", db=db)
    drafted = _draft(db)
    if reviewed:
        drafted = decisions.parent_review(
            drafted["id"], expected_revision=drafted["revision"], mutation_id=_mid(),
            actor=_actor("root"), provenance="p", db=db,
        ).result["decision"]
        db.commit()
        assert drafted["state"] == "parent_reviewed"

    _close_source(db, drafted)

    assert _state(db, drafted["id"]) == "invalidated"
    assert _owner_wakes(db, "child") == [] and _owner_wakes(db, "root") == []


def test_two_questions_from_one_task_read_the_task_and_the_plan_once(db):
    """What a close reads to tell the owner does not grow with the questions it withdraws."""
    from plans import decisions
    from tests.test_attention_queue import _actor, _body

    _delegate(db)
    first = raise_decision(db, "child", "child", title="FIRST")
    second = decisions.draft(
        first["plan_id"], source_node_id=first["source_node_id"], mutation_id=_mid(),
        actor=_actor("child"), provenance="p", db=db, **_body(title="SECOND"),
    ).result["decision"]
    for step in (decisions.parent_review, decisions.raise_to_user):
        second = step(
            second["id"], expected_revision=second["revision"], mutation_id=_mid(),
            actor=_actor("root"), provenance="p", db=db,
        ).result["decision"]
    db.commit()
    statements: list[str] = []
    db.set_trace_callback(statements.append)

    _close_source(db, first)

    db.set_trace_callback(None)
    assert len(_owner_wakes(db, "child")) == 2 and len(_parent_notices(db)) == 2
    # Each question's review node closes through the same hook and asks once for
    # itself; the task and its plan's owner are read once however many it withdrew.
    source_reads = [
        s for s in statements
        if s.startswith("SELECT n.plan_id, n.title, p.owner_kind") and first["source_node_id"] in s
    ]
    assert len(source_reads) == 1, source_reads


def test_the_withdrawn_line_keeps_a_multi_line_title_on_one_line(db):
    decision = raise_decision(db, "child", "child", title="Ship on Monday?\n  Or wait")

    _close_source(db, decision)

    metadata = json.loads(_owner_wakes(db, "child")[0]["metadata"])
    assert metadata["summary"] == "Decision withdrawn: “Ship on Monday? Or wait”"


def test_a_retried_close_never_sends_the_owner_a_second_wake(db):
    decision = raise_decision(db, "child", "child")
    _close_source(db, decision)
    first = _owner_wakes(db, "child")
    assert len(first) == 1

    # The same withdrawal again: nothing is left open to withdraw, and the wake's
    # own identity names this decision and its revision, so neither adds an input.
    assert decision_lifecycle.withdraw_for_closed_source(
        db, decision["source_node_id"], service.CLOSED,
        actor_id="child", provenance="test",
    ) == 0
    db.commit()

    assert _owner_wakes(db, "child") == first


def test_the_users_mark_done_on_the_source_sends_no_wake(db, monkeypatch):
    """SOURCE_DONE settles a task the user settled themselves; the close path is
    the one whose result says nothing about the question."""
    decision = raise_decision(db, "child", "child")

    response = _mark_done(_client(db, monkeypatch), db, decision)

    assert response.status_code == 200, response.text
    assert _state(db, decision["id"]) == "invalidated"
    assert _owner_wakes(db, "child") == []


def test_a_question_that_already_left_the_queue_sends_no_wake(db, monkeypatch):
    """Only a decision this close withdraws is news: one already answered, or
    already withdrawn by the user's Won't do, is not."""
    client = _client(db, monkeypatch)
    answered = raise_decision(db, "child", "child", title="ANSWERED")
    dropped = raise_decision(db, "child", "child", title="WONT DO")
    assert _answer(client, answered).status_code == 200
    assert _wont_do(client, db, dropped).status_code == 200
    db.commit()

    _close_source(db, answered)
    _close_source(db, dropped)

    assert _state(db, answered["id"]) == "answered"
    assert _state(db, dropped["id"]) == "invalidated"
    assert _owner_wakes(db, "child") == []


# --- 3. read-side safety net (a row that escaped the hook) -------------------


@pytest.mark.parametrize("break_it", ["owner_thread", "plan", "source_node"])
def test_an_unanswerable_row_never_enters_the_queue(db, monkeypatch, break_it):
    """Whatever went wrong, the queue offers only rows the answer route accepts."""
    decision = raise_decision(db, "child", "child")
    if break_it == "owner_thread":
        db.execute(
            "UPDATE threads SET lifecycle_state='archived', archived_at='t' "
            "WHERE id='child'",
        )
    elif break_it == "plan":
        db.execute(
            "UPDATE plans SET state='archived' WHERE id=?", (decision["plan_id"],),
        )
    else:
        with raw_plan_seed(db):
            db.execute(
                "UPDATE plan_nodes SET archived_at='t' WHERE id=?",
                (decision["source_node_id"],),
            )
    db.commit()

    assert _queue(_client(db, monkeypatch))["count"] == 0


def test_each_unanswerable_state_would_in_fact_be_refused(db, monkeypatch):
    """The guard mirrors the answer route rather than guessing at it."""
    decision = raise_decision(db, "child", "child")
    with raw_plan_seed(db):
        db.execute(
            "UPDATE plan_nodes SET archived_at='t' WHERE id=?",
            (decision["source_node_id"],),
        )
    db.commit()

    assert _answer(_client(db, monkeypatch), decision).status_code in (403, 404)


def test_an_unanswerable_row_stays_inspectable_rather_than_vanishing(db, monkeypatch):
    """It leaves the queue but not the product: `/raised` still lists it."""
    decision = raise_decision(db, "child", "child")
    db.execute(
        "UPDATE plans SET state='archived' WHERE id=?", (decision["plan_id"],),
    )
    db.commit()
    client = _client(db, monkeypatch)

    assert _queue(client)["count"] == 0
    raised = client.get("/api/attention/raised")

    assert raised.status_code == 200
    assert decision["id"] in [item["external_id"] for item in raised.json()["items"]]


def test_a_decision_with_no_attention_link_is_not_offered(db, monkeypatch):
    raise_decision(db, "child", "child")
    db.execute("DELETE FROM plan_node_artifact_links WHERE role='attention'")
    db.commit()

    assert _queue(_client(db, monkeypatch))["count"] == 0


# --- 4. the starvation invariant --------------------------------------------


def test_a_stranded_head_can_never_starve_a_later_live_decision(db, monkeypatch):
    raise_decision(db, "child", "child", title="STRANDED")
    _archive(db, "child")
    live = raise_decision(db, "other-root", "other-root", title="LIVE")

    client = _client(db, monkeypatch)
    head = _queue(client)

    assert head["count"] == 1
    assert head["current"]["detail"]["title"] == "LIVE"
    assert _answer(client, live).status_code == 200
    assert _queue(client)["count"] == 0


def test_a_corrupt_first_body_still_lets_the_next_decision_through(db, monkeypatch):
    corrupt = raise_decision(db, "child", "child", title="CORRUPT")
    db.execute(
        """UPDATE artifact_identities SET metadata='{"plan_decision":{"nope":1}}'
           WHERE integration='local' AND type='plan-decision' AND external_id=?""",
        (corrupt["id"],),
    )
    raise_decision(db, "other-root", "other-root", title="LIVE")
    db.commit()

    head = _queue(_client(db, monkeypatch))

    assert head["count"] == 1
    assert head["current"]["detail"]["title"] == "LIVE"


# --- 5. concurrency and the generic-clear control ----------------------------


def test_answering_after_the_owner_archived_is_refused_not_half_applied(
    db, monkeypatch,
):
    decision = raise_decision(db, "child", "child")
    client = _client(db, monkeypatch)

    _archive(db, "child")
    response = _answer(client, decision)

    assert response.status_code in (403, 404, 409, 422), response.text
    assert _state(db, decision["id"]) == "invalidated"
    assert _node_state(db, decision["node_id"]) == "closed"


def test_a_generic_clear_cannot_desynchronize_the_queue_from_the_decision(
    db, monkeypatch,
):
    """The queue never offers a generic clear, and one taken out of band is
    caught by the read side rather than leaving a half-settled decision counted."""
    decision = raise_decision(db, "child", "child")
    artifact_id = db.execute(
        """SELECT id FROM artifact_identities
           WHERE integration='local' AND type='plan-decision' AND external_id=?""",
        (decision["id"],),
    ).fetchone()["id"]
    from registry import attention as registry_attention

    from infra.database import write_transaction
    with write_transaction(db, scope="test_attention_setup"):
        registry_attention.clear_attention(
            artifact_id, outcome="dismiss", reason="out of band", db=db,
        )
    db.commit()

    client = _client(db, monkeypatch)
    # Cleared attention leaves the pile, so it leaves the queue with it.
    assert _queue(client)["count"] == 0
    # And the plan's indicator must not keep counting a question nobody can see.
    from plans import decision_projection

    assert decision_projection.awaiting_count([decision["plan_id"]], db=db) == 0


# --- 6. privacy is unchanged --------------------------------------------------


def test_another_users_decision_never_enters_this_users_queue(db, monkeypatch):
    raise_decision(db, "child", "child")

    assert _queue(_client(db, monkeypatch, user_id="user-2"))["count"] == 0


# --- 2c. the user's Won't do on the question itself ---------------------------


def _wont_do(client, db, decision):
    """The exact request the plan pane's one-tap Won't do posts."""
    revision = db.execute(
        "SELECT revision FROM plan_nodes WHERE id=?", (decision["node_id"],),
    ).fetchone()["revision"]
    plan_id = db.execute(
        "SELECT plan_id FROM plan_nodes WHERE id=?", (decision["node_id"],),
    ).fetchone()["plan_id"]
    return client.post(
        f"/api/plans/{plan_id}/mutations",
        json={
            "operation": "close_node", "mutation_id": _mid(),
            "params": {"node_id": decision["node_id"], "expected_revision": revision},
        },
    )


def test_the_users_wont_do_on_a_question_withdraws_it(db, monkeypatch):
    """Report: Won't do on a decision task was refused with
    'use the decision operations', leaving no way to clear it."""
    decision = raise_decision(db, "child", "child")
    client = _client(db, monkeypatch)

    response = _wont_do(client, db, decision)

    assert response.status_code == 200, response.text
    assert _state(db, decision["id"]) == "invalidated"
    assert _attention_state(db, decision["id"]) != "raised"
    assert _node_state(db, decision["node_id"]) == "closed"
    assert _queue(client)["count"] == 0
    owner_line = db.execute(
        """SELECT summary FROM context_change_journal
           WHERE change_kind='plan.user_task_action' ORDER BY seq DESC LIMIT 1""",
    ).fetchone()["summary"]
    assert "The user closed task" in owner_line


def test_an_agent_still_may_not_close_a_question_out_from_under_the_user(db):
    from plans.boundary import PlanActor, mutate

    decision = raise_decision(db, "child", "child")
    plan_id = db.execute(
        "SELECT plan_id FROM plan_nodes WHERE id=?", (decision["node_id"],),
    ).fetchone()["plan_id"]
    revision = db.execute(
        "SELECT revision FROM plan_nodes WHERE id=?", (decision["node_id"],),
    ).fetchone()["revision"]

    with pytest.raises(service.PlanError, match="decision"):
        mutate(plan_id, "close_node", {
            "node_id": decision["node_id"], "expected_revision": revision,
            "reason": "Not needed",
        }, actor=PlanActor("child", "user-1", "project-1"), provenance="test",
            mutation_id=_mid(), db=db)

    assert _state(db, decision["id"]) == "raised"
