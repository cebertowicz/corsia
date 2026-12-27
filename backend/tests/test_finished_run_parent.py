"""A completed workflow run does not block the work above it (#3329).

A run's phase keeps its stored state when the run ends; its record is the
``workflow_run_ended`` event. Accepting the node above reads that record, as
waits (#3145) and a node's own prerequisites (#4208) do, and accepts the
completed run with it. Anything else is still in the way, and the refusal
names it. Closing the node above still asks for the run to be settled first.
"""

import pytest

from infra.database import get_db
from tests.event_routing_helpers import mk_thread
from tests.plan_execution_helpers import add_task, execute_as, finish_turn, open_turn
from tests.test_workflow_run_end import NESTED, PLAIN, _args, _ended, _finish, _state
from tests.test_workflow_runs import Run, SHIP_BODY

pytestmark = pytest.mark.asyncio

REFUSED = "mark done or close what is open, archive what failed: "


def _task(title, parent):
    return {"title": title, "acceptance_criteria": "Done", "size": "XS", "intent": "Know it is done", "parent_id": parent}


async def _started(tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch, {"ship": (SHIP_BODY, PLAIN)})
    reply = await run.start("ship")
    return run, await run.work(), reply["node"]["id"], [step["id"] for step in reply["steps"]]


async def _completed(tmp_path, monkeypatch):
    run, parent, phase, steps = await _started(tmp_path, monkeypatch)
    for step in steps:
        done = await _finish(run, step)
        assert not isinstance(done, str), done
    assert [end["outcome"] for end in _ended(run, phase)] == ["completed"]
    return run, parent, phase


async def test_a_parent_over_a_completed_run_is_accepted_in_one_call(isolated_db, tmp_path, monkeypatch):
    run, parent, phase = await _completed(tmp_path, monkeypatch)

    done = await _finish(run, parent)

    assert not isinstance(done, str), done
    assert (_state(run, parent), _state(run, phase)) == ("accepted", "accepted")
    assert len(_ended(run, phase)) == 1


async def test_the_finished_run_takes_no_new_work_after_its_parent_is_accepted(isolated_db, tmp_path, monkeypatch):
    run, parent, phase = await _completed(tmp_path, monkeypatch)
    await _finish(run, parent)

    added = await run.update("add", _task("Late", phase))

    assert isinstance(added, str) and "finished work takes no new child" in added, added


async def test_a_run_nested_in_a_completed_run_is_accepted_with_it(isolated_db, tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch, NESTED)
    reply = await run.start("outer")
    outer, parent = reply["node"]["id"], await run.work()
    inner, ship = (step["id"] for step in run.children(outer))
    for step in [*(row["id"] for row in run.children(inner)), ship]:
        done = await _finish(run, step)
        assert not isinstance(done, str), done
    assert [end["outcome"] for end in _ended(run, outer)] == ["completed"]

    done = await _finish(run, parent)

    assert not isinstance(done, str), done
    assert {_state(run, node) for node in (parent, outer, inner)} == {"accepted"}


async def test_closing_a_parent_over_a_completed_run_still_names_the_run(isolated_db, tmp_path, monkeypatch):
    """A closed node holds nothing pending beneath it: the stored counts rest on that."""
    run, parent, phase = await _completed(tmp_path, monkeypatch)

    refused = await run.update("close_node", _args(run, parent, reason="Not needed"))

    assert isinstance(refused, str) and refused.rstrip().endswith(f"settle or close them first: {phase}"), refused
    assert _state(run, parent) == "pending"


async def test_a_failed_run_still_blocks_and_the_refusal_names_the_failed_step(isolated_db, tmp_path, monkeypatch):
    run, parent, phase, (draft, review, polish) = await _started(tmp_path, monkeypatch)
    for step in (review, polish):
        await _finish(run, step)
    failed = await run.update("fail", _args(run, draft))
    assert not isinstance(failed, str), failed
    assert [end["outcome"] for end in _ended(run, phase)] == ["failed"]

    refused = await _finish(run, parent)

    assert isinstance(refused, str) and f"{REFUSED}{draft}, {phase}" in refused, refused
    for operation, node, extra in (("archive_node", draft, {}), ("close_node", phase, {"reason": "Not needed"})):
        settled = await run.update(operation, _args(run, node, **extra))
        assert not isinstance(settled, str), settled
    assert not isinstance(await _finish(run, parent), str)


async def test_a_run_that_failed_on_a_closed_step_still_blocks(isolated_db, tmp_path, monkeypatch):
    """No step reads failed here, so only the run's own record says it did not complete."""
    from plans import closure

    run, parent, phase, (draft, review, polish) = await _started(tmp_path, monkeypatch)
    for step in (review, polish):
        await _finish(run, step)
    db = get_db()
    try:
        closure.close_node(draft, reason="Not wanted any more", provenance="test", db=db)
        db.commit()
    finally:
        db.close()
    assert [end["outcome"] for end in _ended(run, phase)] == ["failed"]
    assert _state(run, draft) == "closed"

    refused = await _finish(run, parent)

    assert isinstance(refused, str) and f"{REFUSED}{phase}" in refused, refused


async def test_open_work_blocks_and_the_refusal_names_it(isolated_db, tmp_path, monkeypatch):
    run, parent, phase, (draft, review, polish) = await _started(tmp_path, monkeypatch)
    await _finish(run, draft)

    refused = await _finish(run, parent)

    assert isinstance(refused, str) and f"{REFUSED}{review}, {polish}, {phase}" in refused, refused
    assert draft not in refused


async def test_open_work_beside_a_completed_run_still_blocks(isolated_db, tmp_path, monkeypatch):
    run, parent, phase = await _completed(tmp_path, monkeypatch)
    added = await run.update("add", _task("Tell the readers", parent))
    assert not isinstance(added, str), added

    refused = await _finish(run, parent)

    assert isinstance(refused, str) and refused.rstrip().endswith(f"{REFUSED}{added['node']['id']}"), refused
    assert _state(run, phase) == "pending"  # a refused verdict settles nothing


async def test_work_added_under_a_completed_run_still_blocks(isolated_db, tmp_path, monkeypatch):
    run, parent, phase = await _completed(tmp_path, monkeypatch)
    added = await run.update("add", _task("One more check", phase))
    assert not isinstance(added, str), added

    refused = await _finish(run, parent)

    assert isinstance(refused, str) and added["node"]["id"] in refused, refused


async def test_a_started_run_that_completed_is_accepted_with_its_parent(isolated_db, tmp_path, monkeypatch):
    """Starting a run's phase leaves it active for good; its recorded end is the same."""
    run, parent, phase, steps = await _started(tmp_path, monkeypatch)
    started = await run.update("start", _args(run, phase))
    assert not isinstance(started, str), started
    for step in steps:
        done = await _finish(run, step)
        assert not isinstance(done, str), done
    assert (_state(run, phase), _ended(run, phase)[0]["outcome"]) == ("active", "completed")

    done = await _finish(run, parent)

    assert not isinstance(done, str), done
    assert (_state(run, parent), _state(run, phase)) == ("accepted", "accepted")


async def test_a_completed_run_that_still_waits_is_named_as_what_is_in_the_way(isolated_db, tmp_path, monkeypatch):
    """Its prerequisite is unmet, so it can't be accepted; the parent has no prerequisite of its own."""
    run, parent, phase, steps = await _started(tmp_path, monkeypatch)
    needed = (await run.update("add", {**_task("Permit", None), "parent_id": None}))["node"]["id"]
    waits = await run.update("add_dependency", _args(run, phase, depends_on_node_id=needed))
    assert not isinstance(waits, str), waits
    for step in steps:
        done = await _finish(run, step)
        assert not isinstance(done, str), done
    assert _ended(run, phase)[0]["outcome"] == "completed"

    refused = await _finish(run, parent)

    assert isinstance(refused, str) and refused.rstrip().endswith(f"{REFUSED}{phase}"), refused
    assert not isinstance(await _finish(run, needed), str)
    assert not isinstance(await _finish(run, parent), str)


async def test_the_refusal_names_everything_in_the_way_at_once(isolated_db, tmp_path, monkeypatch):
    run, parent, phase = await _completed(tmp_path, monkeypatch)
    late = (await run.update("add", _task("One more check", phase)))["node"]["id"]
    beside = (await run.update("add", _task("Tell the readers", parent)))["node"]["id"]
    failed = await run.update("fail", _args(run, late))
    assert not isinstance(failed, str), failed

    refused = await _finish(run, parent)

    assert isinstance(refused, str) and refused.rstrip().endswith(f"{REFUSED}{late}, {beside}"), refused


async def test_every_id_named_for_a_failed_nested_run_can_be_settled_as_told(isolated_db, tmp_path, monkeypatch):
    """The inner run is a required step, which no agent may close: the run it failed is what to close."""
    run = Run(tmp_path, monkeypatch, NESTED)
    reply = await run.start("outer")
    outer, parent = reply["node"]["id"], await run.work()
    inner, ship = (step["id"] for step in run.children(outer))
    sketch, note = (step["id"] for step in run.children(inner))
    for step in (note, ship):
        await _finish(run, step)
    failed = await run.update("fail", _args(run, sketch))
    assert not isinstance(failed, str), failed
    assert [end["outcome"] for end in _ended(run, outer)] == ["failed"]

    refused = await _finish(run, parent)

    assert isinstance(refused, str) and refused.rstrip().endswith(f"{REFUSED}{sketch}, {outer}"), refused
    for operation, node, extra in (("archive_node", sketch, {}), ("close_node", outer, {"reason": "Not needed"})):
        settled = await run.update(operation, _args(run, node, **extra))
        assert not isinstance(settled, str), settled
    assert not isinstance(await _finish(run, parent), str)


async def test_a_run_whose_required_nested_run_failed_is_never_accepted(isolated_db, tmp_path, monkeypatch):
    """Marking the outer run itself done names the inner run: nothing above it is there to name instead."""
    run = Run(tmp_path, monkeypatch, NESTED)
    outer = (await run.start("outer"))["node"]["id"]
    inner, ship = (step["id"] for step in run.children(outer))
    sketch, note = (step["id"] for step in run.children(inner))
    for step in (note, ship):
        await _finish(run, step)
    assert not isinstance(await run.update("fail", _args(run, sketch)), str)
    assert not isinstance(await run.update("archive_node", _args(run, sketch)), str)

    refused = await _finish(run, outer)

    assert isinstance(refused, str) and refused.rstrip().endswith(f"{REFUSED}{inner}"), refused
    assert _state(run, outer) == "pending"


async def test_a_plain_phase_whose_work_is_done_still_blocks_and_is_named(isolated_db, tmp_path, monkeypatch):
    """A plain phase has no recorded end, so nothing says it is finished."""
    run, parent, _phase = await _completed(tmp_path, monkeypatch)
    plain = (await run.update("add", {
        "kind": "phase", "title": "Extras", "acceptance_criteria": "Done", "parent_id": parent,
    }))["node"]["id"]
    task = (await run.update("add", _task("Extra", plain)))["node"]["id"]
    done = await _finish(run, task)
    assert not isinstance(done, str), done

    refused = await _finish(run, parent)

    assert isinstance(refused, str) and refused.rstrip().endswith(f"{REFUSED}{plain}"), refused


async def _completed_with_a_worker(tmp_path, monkeypatch):
    """A completed run handed to a worker that is in a Turn with a step of its own open."""
    from plans import service

    run, parent, phase, steps = await _started(tmp_path, monkeypatch)
    worker = mk_thread(f"{run.thread_id}-worker", spawned_by=run.thread_id)
    attached = await run.update("attach_spawned_thread", _args(run, phase, spawned_thread_id=worker))
    assert not isinstance(attached, str), attached
    db = get_db()
    try:
        plan_id = service.ensure_plan("thread", worker, db=db).id
        step = add_task(db, plan_id, "Check the notes").id
        db.commit()
        turn = open_turn(db, worker, "worker-turn")
    finally:
        db.close()
    for node in steps:
        done = await _finish(run, node)
        assert not isinstance(done, str), done
    assert [end["outcome"] for end in _ended(run, phase)] == ["completed"]
    return run, parent, phase, (worker, plan_id, step, turn)


async def test_a_completed_run_whose_worker_is_still_working_is_named_with_the_rest(isolated_db, tmp_path, monkeypatch):
    run, parent, phase, (_worker, _plan, step, turn) = await _completed_with_a_worker(tmp_path, monkeypatch)
    beside = (await run.update("add", _task("Tell the readers", parent)))["node"]["id"]

    refused = await _finish(run, parent)

    assert isinstance(refused, str) and refused.rstrip().endswith(f"{REFUSED}{phase}, {beside}"), refused
    on_the_run = await _finish(run, phase)
    assert isinstance(on_the_run, str) and "worker is still working on it" in on_the_run, on_the_run
    assert not isinstance(await _finish(run, beside), str)
    assert (await _finish(run, parent)).rstrip().endswith(f"{REFUSED}{phase}")

    db = get_db()
    try:
        finish_turn(db, turn.turn_id)
    finally:
        db.close()
    done = await _finish(run, parent)
    assert not isinstance(done, str), done
    assert [_state(run, node) for node in (parent, phase, step)] == ["accepted", "accepted", "closed"]


async def test_a_completed_run_whose_worker_is_blocked_on_its_parent_is_named(isolated_db, tmp_path, monkeypatch):
    """The run's own refusal carries the worker's question, so the parent's names the run."""
    run, parent, phase, (worker, plan_id, step, turn) = await _completed_with_a_worker(tmp_path, monkeypatch)
    blocked = await execute_as(run.registry, turn, worker, "plan_update", {
        "plan_id": plan_id, "mutation_id": "worker-blocks", "operation": "block_node",
        "params": _args(run, step, owner_kind="parent", reason="Which readers?", reason_key="missing_input"),
    })
    assert not blocked.startswith("Error"), blocked
    db = get_db()
    try:
        finish_turn(db, turn.turn_id)
    finally:
        db.close()

    refused = await _finish(run, parent)

    assert isinstance(refused, str) and refused.rstrip().endswith(f"{REFUSED}{phase}"), refused
    assert "Which readers?" in await _finish(run, phase)
