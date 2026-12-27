"""A document still belongs to its work after the item above its step is sent back (#4871).

The step is done, so the send-back of the item that holds it gives the step no
revision of its own: its work goes on in the item's. The document's owner is that
revision, for every way a document names its step. ``test_sent_back_document_owner``
covers a step that is itself sent back, and a hand-over that is.
"""

import json

import pytest

from infra.database import get_db
from plans import archival, artifact_links, closure, related_work, revision_walk, service
from doc_feedback_helpers import seed_document
from tests.plan_writer_authorizer import raw_plan_seed
from tests.test_sent_back_document_owner import (
    _accept, _activate, _delegation, _delivered_page_task, _hand_over, _owner, _plan, _register_for, _reject,
    _return, _review, _run, _send_back, _sits_right_after, _step,
)


@pytest.fixture
def db(isolated_db):
    connection = get_db()
    yield connection
    connection.close()


def _phase(db, plan_id: str, title: str, *, parent_id: str | None = None) -> str:
    return str(service.add_node(
        plan_id, kind="phase", title=title, acceptance_criteria="done", intent=title,
        parent_id=parent_id, actor_id=None, db=db,
    ).id)


def _workflow_step(db, plan_id: str, title: str) -> str:
    return _step(
        db, plan_id, title, parent_id=_run(db, plan_id, "Ship it"),
        workflow_ref="sdlc-process", workflow_step="review", difficulty="routine",
    )


def _done(db, node_id: str) -> None:
    _review(db, node_id)
    _accept(db, node_id)
    db.commit()


def _result(db, node_id: str) -> str:
    artifact_id = seed_document(db, "owner", name="page.md")
    artifact_links.link(node_id, artifact_id, "result", actor_id=None, provenance="test", db=db)
    db.commit()
    return artifact_id


ITEMS = pytest.mark.parametrize("item", [_phase, _workflow_step], ids=["phase", "workflow step"])
NAMED = pytest.mark.parametrize("named", ["registered", "result"])


def _document(db, plan_id: str, node_id: str, named: str) -> str:
    return _register_for(db, plan_id, node_id, "page.md") if named == "registered" else _result(db, node_id)


@ITEMS
@NAMED
def test_a_done_steps_document_belongs_to_the_revision_of_the_item_above_it(db, item, named):
    plan_id = _plan(db)
    above = item(db, plan_id, "The page")
    step = _step(db, plan_id, "Write the page", parent_id=above)
    artifact_id = _document(db, plan_id, step, named)
    _done(db, step)

    first = _send_back(db, above)
    assert _owner(db, plan_id, artifact_id) == first
    second = _send_back(db, first)
    assert _owner(db, plan_id, artifact_id) == second
    _done(db, second)
    assert _owner(db, plan_id, artifact_id) == second


@ITEMS
def test_a_comment_after_the_send_back_lands_beside_the_items_revision(db, item):
    """The agent working the revision is on the document's own work, so it answers the comment."""
    plan_id = _plan(db)
    above = item(db, plan_id, "The page")
    step = _step(db, plan_id, "Write the page", parent_id=above)
    current = _step(db, plan_id, "Later work")
    artifact_id = _register_for(db, plan_id, step, "page.md")
    _done(db, step)
    revision = _send_back(db, above)

    page_task = _delivered_page_task(db, artifact_id)

    # A workflow run's steps keep their order, so the task goes after the run.
    beside = service.get_node(revision, db=db).parent_id or revision
    assert _sits_right_after(db, plan_id, str(beside), page_task)
    assert related_work.to_page_task(db, revision, page_task)
    assert not related_work.to_page_task(db, current, page_task)


def test_the_nearest_item_sent_back_carries_the_work_on(db):
    """The inner item's revision is done inside the outer one, so the outer send-back carries both on."""
    plan_id = _plan(db)
    outer = _phase(db, plan_id, "The site")
    inner = _phase(db, plan_id, "The page", parent_id=outer)
    step = _step(db, plan_id, "Write the page", parent_id=inner)
    artifact_id = _result(db, step)
    _done(db, step)

    revised_page = _send_back(db, inner)
    assert _owner(db, plan_id, artifact_id) == revised_page
    _done(db, revised_page)
    assert _owner(db, plan_id, artifact_id) == revised_page
    revised_site = _send_back(db, outer)
    assert _owner(db, plan_id, artifact_id) == revised_site


def test_a_step_with_its_own_revision_moves_on_with_the_item_once_that_is_done(db):
    plan_id = _plan(db)
    above = _phase(db, plan_id, "The page")
    step = _step(db, plan_id, "Write the page", parent_id=above)
    artifact_id = _register_for(db, plan_id, step, "page.md")

    own = _send_back(db, step)
    assert _owner(db, plan_id, artifact_id) == own
    _done(db, own)
    revision = _send_back(db, above)
    assert _owner(db, plan_id, artifact_id) == revision


@pytest.mark.parametrize("settle", [
    lambda db, step: closure.close_node(step, reason="Dropped", actor_id=None, provenance="test", db=db),
    lambda db, step: (_done(db, step), archival.archive_node(step, db=db)),
], ids=["closed", "archived"])
def test_every_settled_step_goes_on_with_the_item(db, settle):
    """As for the steps under a hand-over: what was sent back is the whole item."""
    plan_id = _plan(db)
    above = _phase(db, plan_id, "The page")
    step = _step(db, plan_id, "Write the page", parent_id=above)
    artifact_id = _result(db, step)
    settle(db, step)
    db.commit()
    assert _owner(db, plan_id, artifact_id) is None

    revision = _send_back(db, above)
    assert _owner(db, plan_id, artifact_id) == revision


def test_an_item_closed_for_good_leaves_the_document_with_no_owner(db):
    plan_id = _plan(db)
    above = _phase(db, plan_id, "The page")
    step = _step(db, plan_id, "Write the page", parent_id=above)
    artifact_id = _result(db, step)
    _done(db, step)
    closure.close_node(above, reason="Not needed", actor_id=None, provenance="test", db=db)
    db.commit()

    assert _owner(db, plan_id, artifact_id) is None


def test_a_send_back_beside_the_step_does_not_take_its_document(db):
    plan_id = _plan(db)
    above = _phase(db, plan_id, "The page")
    step = _step(db, plan_id, "Write the page", parent_id=above)
    beside = _step(db, plan_id, "Draw the picture", parent_id=above)
    artifact_id = _result(db, step)
    _done(db, step)
    _send_back(db, beside)

    assert _owner(db, plan_id, artifact_id) == step


def test_a_revision_stored_beneath_the_item_it_revises_does_not_hang_the_walk(db):
    """No route writes this today; a walk that never ended would hold the database's write lock."""
    plan_id = _plan(db)
    above = _phase(db, plan_id, "The page")
    step = _step(db, plan_id, "Write the page", parent_id=above)
    _done(db, step)
    revision = _send_back(db, above)
    _done(db, revision)
    with raw_plan_seed(db):
        db.execute("UPDATE plan_nodes SET parent_id=? WHERE id=?", (above, revision))
    db.commit()

    assert revision_walk.chain_ends(db, [step]) == {step: revision}


def test_a_workers_item_sent_back_in_its_own_plan_then_goes_on_with_the_hand_over(db):
    """The worker's own send-back comes first; the lead's then carries that revision on."""
    lead_plan, worker_plan = _delegation(db)
    delegated = _hand_over(db, lead_plan, "Delegate the page")
    above = _phase(db, worker_plan, "The page")
    step = _step(db, worker_plan, "Write the page", parent_id=above)
    artifact_id = _result(db, step)
    _done(db, step)

    revised = _send_back(db, above)
    assert _owner(db, worker_plan, artifact_id) == revised
    _return(db, revised)
    _revision, revise = _reject(db, delegated)
    assert _owner(db, worker_plan, artifact_id) == revise


def _copies(db, node_id: str, count: int, name: str) -> list[str]:
    """``count`` more rows like this one, with its events, written directly."""
    node, events = (
        [dict(row) for row in db.execute(f"SELECT * FROM {table} WHERE {column}=? ORDER BY rowid", (node_id,))]
        for table, column in (("plan_nodes", "id"), ("plan_node_events", "node_id"))
    )
    ids = [f"{name}-{number}" for number in range(count)]
    with raw_plan_seed(db):
        for number, copy_id in enumerate(ids):
            rows = [("plan_nodes", {**node[0], "id": copy_id, "commitment_id": copy_id, "order_key": 1000 + number})]
            rows += [
                ("plan_node_events",
                 {**event, "id": f"{copy_id}-{event['id']}", "node_id": copy_id, "causal_event_id": None})
                for event in events
            ]
            for table, row in rows:
                marks = ",".join("?" * len(row))
                db.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({marks})", tuple(row.values()))
    db.commit()
    return ids


def _cost(db, node_ids: list[str]) -> int:
    """The database steps one walk takes: a count of work, the same on any machine."""
    steps = 0

    def count() -> int:
        nonlocal steps
        steps += 1
        return 0

    db.set_progress_handler(count, 1)
    try:
        revision_walk.chain_ends(db, node_ids)
    finally:
        db.set_progress_handler(None, 0)
    return steps


def test_the_walks_cost_grows_with_steps_plus_hand_overs_not_their_product(db):
    """A comment is delivered in a write, so a long-lived worker's history must not hold it up."""
    lead_plan, worker_plan = _delegation(db)
    delegated = _hand_over(db, lead_plan, "Delegate the page")
    step = _step(db, worker_plan, "Write the page")
    _done(db, step)
    steps = _copies(db, step, 60, "step")

    one, many = _cost(db, steps[:1]), _cost(db, steps)
    _copies(db, delegated, 60, "handed")
    one_after, many_after = _cost(db, steps[:1]), _cost(db, steps)

    # 60 more hand-overs cost the same however many steps are asked about.
    assert one_after > one
    assert many_after - many <= 1.1 * (one_after - one), json.dumps([one, many, one_after, many_after])


@pytest.mark.parametrize("handed_over", [False, True], ids=["own plan", "worker's plan"])
def test_the_walks_cost_does_not_grow_with_other_agents_plans(db, handed_over):
    """Databases here never run ANALYZE, so the statement itself must keep the given tasks outermost."""
    if handed_over:
        lead_plan, plan_id = _delegation(db)
        _hand_over(db, lead_plan, "Delegate the page")
    else:
        plan_id = _plan(db)
    step = _step(db, plan_id, "Write the page")
    _done(db, step)
    _cost(db, [step])  # A connection's first walk takes some steps of its own.
    before = _cost(db, [step])

    plan = dict(db.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone())
    with raw_plan_seed(db):
        for number in range(200):
            other = {**plan, "id": f"other-plan-{number}", "owner_id": f"other-agent-{number}"}
            db.execute(
                f"INSERT INTO plans ({','.join(other)}) VALUES ({','.join('?' * len(other))})", tuple(other.values()),
            )
    db.commit()

    assert _cost(db, [step]) == before
