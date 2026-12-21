"""Work of an hour or more says how it runs and what it hands over, in the call that adds it."""

from __future__ import annotations

import json

import pytest

from plans.intent_creation import MAX_INTENT_BYTES
from tests.test_workflow_runs import SHIP_BODY, SHIP_STEPS, Run
from tools import add_needs_workflow
from tools.add_needs_workflow import DELIVERABLE_REFUSAL, DELIVERABLE_TOO, TASK_REFUSAL

pytestmark = pytest.mark.asyncio

REASON = "A one-off letter; no workflow covers it."
DELIVERABLE = "The signed letter, sent."


def _task(**params) -> dict:
    return {"kind": "task", "title": "Write the letter", "acceptance_criteria": "Letter sent",
            "intent": "Answer the landlord", **params}


def _asks_how_it_runs(reply, *, deliverable_too: bool) -> bool:
    """The task refusal, listing the System workflows and this workspace's ``ship``."""
    head, tail = TASK_REFUSAL.split("{names}")
    names = reply.split(head, 1)[1].split(tail, 1)[0].split(", ") if head in reply else []
    rest = reply.split(head + ", ".join(names) + tail, 1)[-1]
    return "general-work" in names and "ship" in names and rest.startswith(DELIVERABLE_TOO) == deliverable_too


def _created_payload(run: Run, node_id: str) -> dict:
    rows = run.rows(
        "SELECT payload_json FROM plan_node_events WHERE node_id=? AND event='node_created'", node_id,
    )
    return json.loads(rows[0]["payload_json"])


@pytest.fixture
def run(isolated_db, tmp_path, monkeypatch):
    return Run(tmp_path, monkeypatch, {"ship": (SHIP_BODY, SHIP_STEPS)})


@pytest.mark.parametrize("size", ["M", "L", "XL", "XXL", "unknown"])
async def test_hour_plus_work_outside_a_run_is_refused_naming_both_ways_and_the_deliverable(run, size):
    before = run.node_count()

    reply = await run.update("add", _task(size=size))

    assert _asks_how_it_runs(reply, deliverable_too=True), reply
    assert run.node_count() == before


async def test_a_reason_without_a_deliverable_is_asked_for_the_deliverable_only(run):
    reply = await run.update("add", _task(size="M", no_workflow_reason=REASON))

    assert DELIVERABLE_REFUSAL.format(kind="task") in reply
    assert "no_workflow_reason" not in reply


async def test_adding_again_with_both_goes_through_and_keeps_them_on_the_creation_record(run):
    reply = await run.update("add", _task(size="L", no_workflow_reason=REASON, deliverable=DELIVERABLE))

    node = reply["node"]
    assert node["size"] == "L"
    payload = _created_payload(run, node["id"])
    assert payload["no_workflow_reason"] == REASON
    assert payload["deliverable"] == DELIVERABLE


@pytest.mark.parametrize("size", ["XS", "S"])
async def test_work_under_an_hour_is_not_asked(run, size):
    reply = await run.update("add", _task(size=size))

    payload = _created_payload(run, reply["node"]["id"])
    assert "no_workflow_reason" not in payload and "deliverable" not in payload


async def test_a_run_of_an_hour_or_more_needs_its_deliverable(run):
    refused = await run.start("ship", size="M", deliverable=None)
    assert DELIVERABLE_REFUSAL.format(kind="run") in refused

    reply = await run.start("ship", size="M", deliverable=DELIVERABLE)
    assert len(run.children(reply["node"]["id"])) == 3
    assert _created_payload(run, reply["node"]["id"])["deliverable"] == DELIVERABLE


async def test_a_task_naming_its_workflow_is_asked_for_its_deliverable_only(run):
    refused = await run.update("add", _task(size="M", workflow_ref="ship"))
    assert DELIVERABLE_REFUSAL.format(kind="task") in refused
    assert "no_workflow_reason" not in refused

    reply = await run.update("add", _task(size="M", workflow_ref="ship", deliverable=DELIVERABLE))
    assert not isinstance(reply, str), reply
    assert _created_payload(run, reply["node"]["id"])["deliverable"] == DELIVERABLE


async def test_work_inside_a_run_is_not_asked_whether_added_or_inserted(run):
    phase = (await run.start("ship", size="M", deliverable=DELIVERABLE))["node"]
    step = run.children(phase["id"])[0]

    added = await run.update("add", _task(size="L", parent_id=phase["id"]))
    under_step = await run.update("add", _task(size="M", parent_id=step["id"]))
    inserted = await run.update("insert", _task(size="M", before_node_id=step["id"]))

    assert all(not isinstance(reply, str) for reply in (added, under_step, inserted)), (
        added, under_step, inserted,
    )


async def test_an_insert_beside_plain_work_is_asked(run):
    plain = await run.update("add", _task(size="S", parent_id=await run.work()))

    reply = await run.update("insert", _task(size="M", before_node_id=plain["node"]["id"]))

    assert _asks_how_it_runs(reply, deliverable_too=True), reply


async def test_a_temporary_workers_tasks_are_not_asked(run, monkeypatch):
    seen: list[str] = []

    def attached(thread_id, *, db=None):
        seen.append(thread_id)
        return True

    monkeypatch.setattr(add_needs_workflow, "has_open_structured_attachment", attached)

    reply = await run.update("add", _task(size="L"))

    assert not isinstance(reply, str), reply
    assert seen == [run.thread_id]


async def test_an_edit_that_raises_the_size_is_not_asked(run):
    node = (await run.update("add", _task(size="S")))["node"]

    reply = await run.update("edit", {
        "node_id": node["id"], "expected_revision": run.revision(node["id"]), "size": "L",
    })

    assert not isinstance(reply, str), reply


@pytest.mark.parametrize("field", ["no_workflow_reason", "deliverable"])
@pytest.mark.parametrize("value", ["   ", "x" * (MAX_INTENT_BYTES + 1)])
async def test_a_blank_or_oversized_stated_field_is_refused(run, field, value):
    params = {"no_workflow_reason": REASON, "deliverable": DELIVERABLE, field: value}

    reply = await run.update("add", _task(size="S", **params))

    assert isinstance(reply, str) and field in reply
