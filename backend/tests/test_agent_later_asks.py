"""An ask whose agent set its own task aside waits in the person's Later; it never leaves Activity.

Every step is the real one: the agent raises and parks through the plan's mutations, Activity is read
through its own route, and the person answers through the call each surface uses. A paused plan or task
still defers its asks (``test_plan_pause_defers_person_ask``), and every other reader keeps the whole rule.
"""

from __future__ import annotations

import uuid

import pytest

from plans import ask_place, ask_place_read, decisions, operator_projection, service
from plans.boundary import PlanActor, mutate
from registry import attention
from tests.test_ask_pile_journeys import _ask, _asked, _document, _pile, _plan_op
from tests.test_later_pile_places import AGENT, _activity, _add_user_task, _client, db, person  # noqa: F401
from tests.test_plan_decisions import _draft_kwargs

PERSON = PlanActor(None, "user", None, kind="user")
SET_ASIDE = {"by": "agent", "reason": "agent_later", "note": "Owner", "written_by": "owner"}


def _id() -> str:
    return uuid.uuid4().hex


def _node_op(db, plan_id: str, node_id: str, operation: str, actor: PlanActor = AGENT, **params) -> None:
    _plan_op(db, plan_id, operation, {"node_id": node_id, **params}, actor)
    db.commit()


def _park(db, ask: dict, later: bool = True) -> None:
    """The agent moves its own asking work to its plan's Later, or takes it back."""
    _node_op(db, ask["plan"], ask["parks"], "edit", later=later,
             **({"reason": "Waits behind the release"} if later else {}))
    assert bool(service._node_row(db, ask["node"])["later"]) is later


def _task_ask(db) -> dict:
    plan_id = service.ensure_plan("thread", "owner", db=db).id
    node_id = _add_user_task(db, plan_id)["node"]["id"]

    def answer():
        _node_op(db, plan_id, node_id, "mark_done", PERSON)
    return {"plan": plan_id, "node": node_id, "parks": node_id, "key": f"task:{node_id}", "answer": answer}


def _review_ask(db) -> dict:
    plan_id, node_id, artifact_id, hold = _asked(db)
    return _review(db, plan_id, node_id, artifact_id, hold)


def _review_on_active_task_ask(db) -> dict:
    """The shape that was hidden in use: a task under way that holds a review request."""
    plan_id = service.ensure_plan("thread", "owner", db=db).id
    node_id = service.add_node(plan_id, kind="task", title="Trace folders", acceptance_criteria="Read", db=db).id
    _node_op(db, plan_id, node_id, "activate")
    artifact_id = _document(db, "folders.md")
    return _review(db, plan_id, node_id, artifact_id, _ask(db, plan_id, node_id, artifact_id))


def _review(db, plan_id, node_id, artifact_id, hold) -> dict:
    def answer():
        attention.clear_attention(
            artifact_id, outcome="answer", verdict="approved", hold_ids=[hold],
            require_hold_ids=True, db=db, by_person=True,
        )
        db.commit()
    return {"plan": plan_id, "node": node_id, "parks": node_id, "key": f"review:{artifact_id}", "answer": answer}


def _decision_ask(db, item_parked: bool = False) -> dict:
    """A decision's step sits beside the work it came from, so parking that item parks it too."""
    plan_id = service.ensure_plan("thread", "owner", db=db).id
    item = service.add_node(plan_id, kind="phase", title="Storage", acceptance_criteria="Chosen", db=db).id
    source = service.add_node(plan_id, kind="task", title="Pick a store", acceptance_criteria="Picked",
                              parent_id=item, db=db).id
    db.commit()
    if item_parked:
        _node_op(db, plan_id, item, "edit", later=True, reason="Waits behind the release")
    common = dict(actor=AGENT, provenance="test.agent_later", db=db)
    decision = decisions.draft(plan_id, source_node_id=source, mutation_id=_id(), **common,
                               **_draft_kwargs(title="Which store?")).result["decision"]
    for step in (decisions.parent_review, decisions.raise_to_user):
        decision = step(decision["id"], expected_revision=decision["revision"], mutation_id=_id(),
                        **common).result["decision"]
    db.commit()

    def answer():
        decisions.answer(decision["id"], option_id="A", expected_revision=decision["revision"], mutation_id=_id(),
                         actor=PERSON, provenance="test.agent_later", db=db)
        db.commit()
    return {"plan": plan_id, "node": decision["node_id"], "parks": item,
            "key": f"decision:{decision['id']}", "answer": answer}


ASKS = {"task": _task_ask, "review": _review_ask, "review on an active task": _review_on_active_task_ask,
        "decision": _decision_ask}


@pytest.fixture(params=list(ASKS))
def ask(request, db, person):  # noqa: F811
    return ASKS[request.param](db)


def _listed(client, key: str) -> tuple[dict | None, int, int]:
    read = _activity(client)
    return next((row for row in read["items"] if row["key"] == key), None), read["today_count"], read["later_count"]


def test_an_ask_its_agent_set_aside_waits_in_later_and_comes_back(db, ask, monkeypatch):  # noqa: F811
    client = _client(db, monkeypatch)
    row, today, later = _listed(client, ask["key"])
    assert (row["place"], today, later) == ("today", 1, 0)

    _park(db, ask)
    row, today, later = _listed(client, ask["key"])
    assert row is not None, "the ask left Activity"
    assert (row["place"], row["place_reason"], today, later) == ("later", SET_ASIDE, 0, 1)

    _park(db, ask, later=False)
    row, today, later = _listed(client, ask["key"])
    assert (row["place"], row["place_reason"], today, later) == ("today", None, 1, 0)


def test_a_decision_raised_under_an_item_already_in_later_is_listed_there(db, person, monkeypatch):  # noqa: F811
    client = _client(db, monkeypatch)
    ask = _decision_ask(db, item_parked=True)
    assert service._node_row(db, ask["node"])["later"]
    row, today, later = _listed(client, ask["key"])
    assert row is not None, "the decision never reached Activity"
    assert (row["place"], row["place_reason"], today, later) == ("later", SET_ASIDE, 0, 1)
    ask["answer"]()
    assert _listed(client, ask["key"]) == (None, 0, 0)


def test_the_plan_rows_menu_reads_an_ask_its_agent_set_aside_as_activity_lists_it(db, ask, monkeypatch):  # noqa: F811
    """The menu's own read (``ask_place_node``) keeps the ask, says Later and why, and follows Back to Today."""
    client = _client(db, monkeypatch)
    for later, place in ((False, None), (True, None), (True, "today"), (False, None)):
        if later is not bool(service._node_row(db, ask["node"])["later"]):
            _park(db, ask, later)
        if place:
            assert client.post("/api/attention/places", json={"key": ask["key"], "place": place}).status_code == 200
        listed = _listed(client, ask["key"])[0]
        read = client.get(f"/api/attention/places/nodes/{ask['node']}").json()["ask"]
        assert read == {field: listed[field] for field in ("key", "place", "place_reason")}
        assert read["place"] == ("later" if later and not place else "today")


def test_an_ask_its_agent_set_aside_can_be_answered(db, ask, monkeypatch):  # noqa: F811
    client = _client(db, monkeypatch)
    _park(db, ask)
    assert _listed(client, ask["key"])[0] is not None
    ask["answer"]()
    assert _listed(client, ask["key"]) == (None, 0, 0)
    assert db.execute("SELECT count(*) FROM plan_node_holds WHERE cleared_at IS NULL").fetchone()[0] == 0


def test_the_persons_back_to_today_wins_and_leaves_the_agents_work_parked(db, ask, monkeypatch):  # noqa: F811
    client = _client(db, monkeypatch)
    _park(db, ask)
    moved = client.post("/api/attention/places", json={"key": ask["key"], "place": "today"})
    assert moved.status_code == 200, moved.text
    row, today, later = _listed(client, ask["key"])
    assert (row["place"], today, later) == ("today", 1, 0)
    assert bool(service._node_row(db, ask["node"])["later"])


@pytest.mark.parametrize("parked", [False, True])
def test_a_paused_plan_still_defers_the_ask(db, ask, monkeypatch, parked):  # noqa: F811
    client = _client(db, monkeypatch)
    if parked:
        _park(db, ask)

    def lifecycle(operation: str) -> None:
        mutate(ask["plan"], operation, {"expected_revision": service._plan_row(db, ask["plan"])["revision"]},
               actor=PERSON, provenance=f"api.plans.{operation}", mutation_id=_id(), db=db)
        db.commit()

    lifecycle("pause")
    assert _listed(client, ask["key"]) == (None, 0, 0)
    lifecycle("resume")
    assert _listed(client, ask["key"])[0]["place"] == ("later" if parked else "today")


@pytest.mark.parametrize("parked", [False, True])
def test_a_paused_task_still_defers_the_ask(db, ask, monkeypatch, parked):  # noqa: F811
    client = _client(db, monkeypatch)
    if parked:
        _park(db, ask)
    _node_op(db, ask["plan"], ask["node"], "pause_node", PERSON)
    assert _listed(client, ask["key"]) == (None, 0, 0)


def test_a_draft_whose_review_its_agent_set_aside_waits_in_later(db, person):  # noqa: F811
    """A draft with a review open is one row, the draft's, so the set-aside has to reach that row."""
    ask = _review_ask(db)
    artifact_id = ask["key"].split(":", 1)[1]

    def placed(artifact):
        row = {"key": "draft:d1", "kind": "draft", "detail": {"artifact_id": artifact}}
        ask_place_read.annotate(db, "user", [row])
        return row["place"], row["place_reason"]

    assert placed(artifact_id) == ("today", None)
    _park(db, ask)
    assert placed(artifact_id) == ("later", SET_ASIDE)
    assert placed(None) == ("today", None)


def test_the_ranking_agent_sees_no_ask_its_agent_set_aside(db, ask):  # noqa: F811
    """``activity_queue`` feeds the ranking tool and its new-items note; neither says which item waits in Later."""
    from api.attention import activity_queue

    def keys():
        return [row["key"] for row in activity_queue(db, "user", view="activity")[0]]

    assert ask["key"] in keys()
    _park(db, ask)
    assert ask["key"] not in keys()
    ask_place.person_move(db, "user", ask["key"], "today")  # brought back, it needs an order again
    assert ask["key"] in keys()
    ask_place.person_move(db, "user", ask["key"], "later")
    assert ask["key"] in keys()  # his own Later is still the lead's to order
    _park(db, ask, later=False)
    assert ask["key"] in keys()


def test_every_other_reader_still_treats_a_parked_ask_as_asking_no_one(db, ask):  # noqa: F811
    """The dock, the raised list, the roll-up and the plan keep the whole rule: Later asks no one there."""
    from api.attention import _queue_for

    external = ask["key"].split(":", 1)[1]
    _park(db, ask)
    # list_raised is the raw source: it keeps a decision, which its readers then mark deferred.
    raw = {external} if ask["key"].startswith("decision:") else set()
    assert _pile(db) == {"raised": set(), "rollup": set(), "queue": set(), "list_raised": raw}
    assert [row for row in _queue_for("user", db=db) if row["external_id"] == external] == []
    pane = operator_projection.read_thread("owner", actor=PERSON, db=db)["plans"][0]
    row = next(node for node in pane["nodes"] if node["id"] == ask["node"])
    assert row["requires_user_action"] is False
