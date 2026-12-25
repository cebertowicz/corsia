"""``ask_open``: Activity lists the plan row's ask, in Today or Later.

The plan's menu and its Pause rule go by it. ``requires_user_action`` means owed now, so it is false for an ask
whose agent set its own task aside, which Activity still lists in Later. Every case puts one ask through both real
reads, Activity's route and the plan's projection, and they must agree.
"""

from __future__ import annotations

import pytest

from plans import decisions, operator_projection, service, status
from plans.boundary import mutate
from tests.test_agent_later_asks import ASKS, PERSON, _id, _listed, _node_op, _park
from tests.test_ask_pile_journeys import _ask, _asked, _document, _withdraw
from tests.test_later_pile_places import AGENT, _add_user_task, _client, db, person  # noqa: F401
from tests.test_plan_decisions import _draft_kwargs


def _plan_row(db, node_id: str) -> dict:  # noqa: F811
    pane = operator_projection.read_thread("owner", actor=PERSON, db=db)["plans"][0]
    return next(node for node in pane["nodes"] if node["id"] == node_id)


def _person_moves(client, ask, place: str) -> None:
    moved = client.post("/api/attention/places", json={"key": ask["key"], "place": place})
    assert moved.status_code == 200, moved.text


def _nothing(db, client, ask) -> None:  # noqa: F811
    """The ask was raised, and nobody has moved it."""


def _person_later(db, client, ask) -> None:  # noqa: F811
    _person_moves(client, ask, "later")


def _agent_later(db, client, ask) -> None:  # noqa: F811
    _park(db, ask)


def _agent_later_then_back(db, client, ask) -> None:  # noqa: F811
    _park(db, ask)
    _person_moves(client, ask, "today")


def _paused_task(db, client, ask) -> None:  # noqa: F811
    _node_op(db, ask["plan"], ask["node"], "pause_node", PERSON)


def _paused_plan(db, client, ask) -> None:  # noqa: F811
    revision = service._plan_row(db, ask["plan"])["revision"]
    mutate(ask["plan"], "pause", {"expected_revision": revision}, actor=PERSON, provenance="api.plans.pause",
           mutation_id=_id(), db=db)
    db.commit()


def _agent_later_and_paused_task(db, client, ask) -> None:  # noqa: F811
    _park(db, ask)
    _paused_task(db, client, ask)


def _agent_later_and_paused_plan(db, client, ask) -> None:  # noqa: F811
    _park(db, ask)
    _paused_plan(db, client, ask)


#: What happened to a raised ask -> where Activity lists it (None: nowhere), and whether it is owed now.
RAISED = {
    "waits on the person": (_nothing, "today", True),
    "the person set it aside": (_person_later, "later", True),
    "its agent set its task aside": (_agent_later, "later", False),
    "set aside by its agent, then Back to Today": (_agent_later_then_back, "today", False),
    "its task is paused": (_paused_task, None, False),
    "its plan is paused": (_paused_plan, None, False),
    "set aside by its agent, and its task paused": (_agent_later_and_paused_task, None, False),
    "set aside by its agent, and its plan paused": (_agent_later_and_paused_plan, None, False),
}


@pytest.mark.parametrize("happened", list(RAISED))
@pytest.mark.parametrize("kind", list(ASKS))
def test_the_plan_row_and_activity_agree_on_an_open_ask(db, person, monkeypatch, kind, happened):  # noqa: F811
    client = _client(db, monkeypatch)
    ask = ASKS[kind](db)
    act, place, owed = RAISED[happened]
    act(db, client, ask)

    listed = _listed(client, ask["key"])[0]
    row = _plan_row(db, ask["node"])
    assert (listed and listed["place"]) == place
    assert row.get("ask_open") is (listed is not None)
    assert row["requires_user_action"] is owed


def _task_behind_an_agents(db) -> str:  # noqa: F811
    plan_id = service.ensure_plan("thread", "owner", db=db).id
    first = service.add_node(plan_id, kind="task", title="Fill in the form", acceptance_criteria="Filled", db=db)
    node_id = _add_user_task(db, plan_id)["node"]["id"]
    service.add_dependency(node_id, first.id, db=db)
    return node_id


def _withdrawn_review(db) -> str:  # noqa: F811
    plan_id, node_id, _artifact_id, hold = _asked(db)
    _withdraw(db, plan_id, node_id, hold)
    return node_id


def _unraised_question(db) -> str:  # noqa: F811
    plan_id = service.ensure_plan("thread", "owner", db=db).id
    source = service.add_node(plan_id, kind="task", title="Pick a store", acceptance_criteria="Picked", db=db)
    db.commit()
    drafted = decisions.draft(plan_id, source_node_id=source.id, mutation_id=_id(), actor=AGENT,
                              provenance="test.ask_open", db=db, **_draft_kwargs()).result["decision"]
    return drafted["node_id"]


@pytest.mark.parametrize("make", [_task_behind_an_agents, _withdrawn_review, _unraised_question])
def test_a_row_that_does_not_wait_on_the_person_has_no_open_ask(db, person, monkeypatch, make):  # noqa: F811
    client = _client(db, monkeypatch)
    node_id = make(db)
    db.commit()

    read = client.get("/api/attention/queue?view=activity").json()
    row = _plan_row(db, node_id)
    assert (read["items"], read["today_count"], read["later_count"]) == ([], 0, 0)
    assert row.get("ask_open") is False
    assert row["requires_user_action"] is False


@pytest.mark.parametrize("happened", [name for name, (_act, place, _owed) in RAISED.items() if place])
@pytest.mark.parametrize("kind", list(ASKS))
def test_the_persons_own_ask_offers_no_pause_while_it_is_open(db, person, monkeypatch, kind, happened):  # noqa: F811
    """The same menu sets it aside there. A review is asked from the agent's own task, so it keeps Pause."""
    ask = ASKS[kind](db)
    RAISED[happened][0](db, _client(db, monkeypatch), ask)
    assert ("pause_node" in _plan_row(db, ask["node"])["user_actions"]) is ("review" in kind)


@pytest.mark.parametrize("parked", [False, True])
@pytest.mark.parametrize("kind", list(ASKS))
def test_a_finished_task_has_no_open_ask(db, person, monkeypatch, kind, parked):  # noqa: F811
    client = _client(db, monkeypatch)
    ask = ASKS[kind](db)
    if parked:
        _park(db, ask)
    ask["answer"]()
    if service._node_row(db, ask["node"])["state"] in ("pending", "active"):
        _node_op(db, ask["plan"], ask["node"], "mark_done", PERSON)

    row = _plan_row(db, ask["node"])
    assert row["state"] == "accepted"
    assert _listed(client, ask["key"])[0] is None
    assert (row.get("ask_open"), row["requires_user_action"], row["user_actions"]) == (False, False, [])


@pytest.mark.parametrize("parked", [False, True])
def test_a_step_with_open_work_under_it_has_no_row_in_activity_and_keeps_pause(db, person, monkeypatch, parked):  # noqa: F811
    """Activity lists the person's leaves only, so the row has no open ask and nothing to set aside."""
    client = _client(db, monkeypatch)
    plan_id = service.ensure_plan("thread", "owner", db=db).id
    run = service.add_node(plan_id, kind="phase", title="Open the account", acceptance_criteria="Open",
                           workflow_ref="example", intent="Open the account", db=db)
    step = _add_user_task(db, plan_id, parent_id=run.id, workflow_step="sign", difficulty="routine")["node"]["id"]
    service.add_node(plan_id, kind="task", title="Find the branch", acceptance_criteria="Found", parent_id=step, db=db)
    db.commit()
    if parked:
        _park(db, {"plan": plan_id, "node": step, "parks": step})

    row = _plan_row(db, step)
    assert row.get("ask_open") is False
    assert row["requires_user_action"] is not parked
    assert _listed(client, f"task:{step}")[0] is None
    assert client.get(f"/api/attention/places/nodes/{step}").json()["ask"] is None
    assert row["user_actions"] == ["reorder", "mark_done", "pause_node", "close_node"]


@pytest.mark.parametrize("assignee", [None, "user"])
def test_a_document_asked_from_a_step_with_open_work_under_it_stays_open(db, person, monkeypatch, assignee):  # noqa: F811
    """Only the person's own task leaves Activity when work opens under it; a document asked from it stays listed."""
    plan_id = service.ensure_plan("thread", "owner", db=db).id
    run = service.add_node(plan_id, kind="phase", title="Open the account", acceptance_criteria="Open",
                           workflow_ref="example", intent="Open the account", db=db)
    if assignee:
        step = _add_user_task(db, plan_id, parent_id=run.id, workflow_step="sign", difficulty="routine")["node"]["id"]
    else:
        step = service.add_node(plan_id, kind="task", title="Draft the letter", acceptance_criteria="Drafted",
                                parent_id=run.id, workflow_step="sign", difficulty="routine", db=db).id
    artifact_id = _document(db, "letter.md")
    _ask(db, plan_id, step, artifact_id)
    service.add_node(plan_id, kind="task", title="Find the branch", acceptance_criteria="Found", parent_id=step, db=db)
    db.commit()

    assert _listed(_client(db, monkeypatch), f"review:{artifact_id}")[0] is not None
    assert _plan_row(db, step).get("ask_open") is True


def test_an_agents_read_of_one_task_leaves_the_panes_field_out(db, person):  # noqa: F811
    ask = ASKS["task"](db)
    detail = status.node_detail(db, service._plan_row(db, ask["plan"]), ask["node"], actor=AGENT)
    assert detail["requires_user_action"] is True
    assert "ask_open" not in detail
