"""One action that ends a workflow run and settles its row tells what waits on it one outcome (#5430)."""

import pytest

from infra.database import get_db
from tests.test_run_end_settles_waiters import (
    _args, _blocked_events, _causes, _done, _outcomes, _start, _waited_on_from_another_plan, accept_workers_returned_step,
)

# These tests read the queued wake. Driving it would start a real Turn that can outlive the test's event loop.
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("held_wake_drives")]

#: The optional step doesn't wait on the required one, so it stays open when that one fails.
SIDE_BY_SIDE = (
    "    - {id: draft, required: true, check: Draft exists, difficulty: {default: routine}}\n"
    "    - {id: polish, required: false, check: Polished, difficulty: {default: routine}}\n"
)


async def _one_step_from_its_end(tmp_path, monkeypatch, *, start, draft_ends):
    """A run whose required step is ``failed`` or ``done`` and whose optional step is still open."""
    run, phase, (draft, polish), other, task = await _waited_on_from_another_plan(tmp_path, monkeypatch, SIDE_BY_SIDE)
    if start:
        await _start(run, phase)
    if draft_ends == "done":
        await _done(run, draft)
    else:
        failed = await run.update("fail", {"node_id": draft, "expected_revision": run.revision(draft)})
        assert not isinstance(failed, str), failed
    assert _outcomes(run, other) == []
    return run, phase, draft, polish, other, task


async def _bulk(run, operation, nodes, **extra):
    reply = await run.update(operation, {"node_ids": nodes, **extra})
    assert not isinstance(reply, str), reply
    assert reply["refused"] == [], reply


def _bulk_archive_as_person(run, nodes):
    from plans.boundary import PlanActor
    from tests.plan_close_next_helpers import plan_update

    user = run.rows("SELECT user_id FROM threads WHERE id=?", run.thread_id)[0]["user_id"]
    db = get_db()
    try:
        reply = plan_update(db, run.plan_id, "archive_node", {"node_ids": nodes}, actor=PlanActor(None, user, None, kind="user"))
        assert reply["refused"] == [], reply
        db.commit()
    finally:
        db.close()


@pytest.mark.parametrize("start", [False, True])
@pytest.mark.parametrize(("draft_ends", "told"), [("failed", "closed"), ("done", "done")])
async def test_one_bulk_close_of_a_runs_last_step_and_the_run_tells_one_outcome(
    isolated_db, tmp_path, monkeypatch, start, draft_ends, told,
):
    run, phase, _draft, polish, other, task = await _one_step_from_its_end(
        tmp_path, monkeypatch, start=start, draft_ends=draft_ends,
    )

    await _bulk(run, "close_node", [polish, phase], reason="Not wanted any more")

    assert _outcomes(run, other) == [told]
    assert _causes(task) == ([], {})
    assert _blocked_events(run, task)[-1] == "blocked_cleared"


@pytest.mark.parametrize("start", [False, True])
async def test_one_bulk_archive_of_a_completed_run_still_tells_that_it_was_done(
    isolated_db, tmp_path, monkeypatch, start,
):
    run, phase, draft, polish, other, task = await _one_step_from_its_end(
        tmp_path, monkeypatch, start=start, draft_ends="done",
    )

    await _bulk(run, "archive_node", [polish, draft, phase])

    assert _outcomes(run, other) == ["done"]
    assert _causes(task) == ([], {})
    assert _blocked_events(run, task)[-1] == "blocked_cleared"


@pytest.mark.parametrize("start", [False, True])
async def test_a_persons_bulk_archive_of_a_failed_run_still_tells_the_runs_own_plan_that_it_failed(
    isolated_db, tmp_path, monkeypatch, start,
):
    """An archive tells nobody in the run's own plan, so there the failure is the only news."""
    run, phase, draft, polish, _other, _task = await _one_step_from_its_end(
        tmp_path, monkeypatch, start=start, draft_ends="failed",
    )
    added = await run.update("add", {
        "title": "Send the notes", "acceptance_criteria": "Sent", "size": "XS", "intent": "Send",
    })
    waiting = added["node"]["id"]
    edge = await run.update("add_dependency", _args(run, waiting, depends_on_node_id=phase))
    assert not isinstance(edge, str), edge

    _bulk_archive_as_person(run, [polish, draft, phase])

    assert _outcomes(run, run.thread_id) == ["failed"]
    assert _causes(waiting) == ([], {})


@pytest.mark.parametrize("operation", ["close_node", "archive_node"])
async def test_a_bulk_call_that_only_ends_the_run_tells_that_it_failed(isolated_db, tmp_path, monkeypatch, operation):
    """Nothing in the call settles the run itself, so the failure held back until the end is the news."""
    run, _phase, _draft, polish, other, task = await _one_step_from_its_end(
        tmp_path, monkeypatch, start=True, draft_ends="failed",
    )

    await _bulk(run, operation, [polish], **({"reason": "Not needed"} if operation == "close_node" else {}))

    assert _outcomes(run, other) == ["failed"]
    assert [cause["reason_key"] for cause in _causes(task)[0]] == ["dependency_failed"]


async def test_a_run_whose_own_close_is_refused_is_told_as_failed(isolated_db, tmp_path, monkeypatch):
    """The refused close takes back only its own write; the run still ended in this call."""
    import plans.service as service
    from plans import closure

    run, phase, _draft, polish, other, task = await _one_step_from_its_end(
        tmp_path, monkeypatch, start=True, draft_ends="failed",
    )
    original = closure.close_node

    def refusing_the_run(node_id, **kwargs):
        node = original(node_id, **kwargs)
        if node_id == phase:
            raise service.PlanError("still held")
        return node

    monkeypatch.setattr(closure, "close_node", refusing_the_run)

    reply = await run.update("close_node", {"node_ids": [polish, phase], "reason": "Not wanted any more"})

    assert not isinstance(reply, str), reply
    assert [entry["node_id"] for entry in reply["refused"]] == [phase]
    assert _outcomes(run, other) == ["failed"]
    assert [cause["reason_key"] for cause in _causes(task)[0]] == ["dependency_failed"]


@pytest.mark.parametrize(("start", "told", "row"), [
    (True, "closed", "closed"),
    # Nothing closes the row of a run nobody started, so its end is the only news.
    (False, "failed", "pending"),
])
async def test_accepting_a_worker_whose_last_step_ends_its_failed_run_tells_one_outcome(
    isolated_db, tmp_path, monkeypatch, start, told, row,
):
    run, phase, _draft, polish, other, _task = await _one_step_from_its_end(
        tmp_path, monkeypatch, start=start, draft_ends="failed",
    )

    await accept_workers_returned_step(run, monkeypatch, polish)

    states = {node["id"]: node["state"] for node in run.rows("SELECT id,state FROM plan_nodes WHERE plan_id=?", run.plan_id)}
    assert (states[polish], states[phase]) == ("accepted", row)
    assert _outcomes(run, other) == [told]
