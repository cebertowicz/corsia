"""A completed workflow run does not block the work above it (#3329).

A run's phase keeps its stored state when the run ends; its record is the
``workflow_run_ended`` event. Accepting the node above reads that record, as
waits (#3145) and a node's own prerequisites (#4208) do, and accepts the
completed run with it. Anything else is still in the way, and the refusal
names it. Closing the node above still asks for the run to be settled first.
"""

import pytest

from infra.database import get_db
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
