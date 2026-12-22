"""The two blocking database calls named in the Dec 17 stall dumps run off the loop.

A4 (12.6 s): the DuckDB product-event INSERT reached from ``tools.plans``' plan read.
D1 (11.0 s): the SQLite pricing-table SELECT reached from ``llm.base_streaming``'s
streaming attempt. Each is now handed to an existing ``db_async`` helper, so the row
is still written and the cost still computed, but on a worker thread, not the loop.

Each test records ``threading.get_ident()`` inside the patched blocking function and
compares it with the event-loop thread, which is what "off the loop" means here.
"""

from __future__ import annotations

import json
import threading

import pytest

# The db fixture and thread helper come from the plan-read suites.
from tests.test_current_plan_delivery import _insert_thread, db  # noqa: F401


# ---------------------------------------------------------------------------
# (c) plan-read DuckDB event write — stall dump A4
# ---------------------------------------------------------------------------

def _reader_and_owner(db) -> None:
    for project in ("project-a", "project-b"):
        db.execute(
            "INSERT INTO projects (id,name,created_at,updated_at) VALUES (?,?,?,?)",
            (project, project, "t", "t"),
        )
    _insert_thread(db, "reader", project_id="project-a")
    _insert_thread(db, "owner", user_id="user-1", project_id="project-a")
    db.commit()


@pytest.mark.asyncio
async def test_plan_read_event_write_runs_off_the_loop(db, monkeypatch):
    from plans import service
    from tests.test_current_plan_bounded_read import _tool_env
    from tools import plan_read_events

    _reader_and_owner(db)
    plan = service.ensure_plan("thread", "owner", db=db)
    service.add_node(plan.id, kind="task", title="Fix", acceptance_criteria="Green", db=db)
    db.commit()

    tools = _tool_env(db, monkeypatch)
    monkeypatch.setattr(
        tools, "_require_context",
        lambda _kwargs: ("reader", {"user_id": "user-1", "project_id": "project-a"}),
    )

    loop_thread = threading.get_ident()
    emitted_on: list[int] = []

    def record_emit_thread(*_args, **_kwargs):
        emitted_on.append(threading.get_ident())

    monkeypatch.setattr(plan_read_events, "emit_product_event", record_emit_thread)

    read = json.loads(await tools.PlanReadTool().execute(thread_id="owner"))

    assert read["plan"]["id"] == plan.id  # the read still happened
    assert emitted_on, "the plan read emitted no product event"
    assert all(ident != loop_thread for ident in emitted_on), (
        "the DuckDB product-event write ran on the event-loop thread"
    )


# ---------------------------------------------------------------------------
# (a) streaming pricing SELECT — stall dump D1
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_streaming_pricing_read_runs_off_the_loop(monkeypatch):
    from llm import base_streaming, pricing

    loop_thread = threading.get_ident()
    priced_on: list[int] = []

    def record_cost_thread(model, usage, call_time=None):
        priced_on.append(threading.get_ident())
        return 0.5

    monkeypatch.setattr(pricing, "calculate_cost", record_cost_thread)

    async def fake_drain(*_args, **_kwargs):
        return base_streaming._StreamDrainResult(
            first_delta_ns=None,
            content_parts=["hi"],
            reasoning_parts=[],
            tool_calls_by_idx={},
            finish_reason="stop",
            usage={
                "prompt_tokens": 1, "completion_tokens": 1,
                "cache_creation_tokens": 0, "cache_read_tokens": 0,
            },
            cut_off=None,
        )

    monkeypatch.setattr(base_streaming, "_drain_stream", fake_drain)

    async def fake_acompletion(**_kwargs):
        return object()

    response = await base_streaming._streaming_attempt(
        {}, "openai/test", None, None, None, None, fake_acompletion, {},
    )

    assert response.usage["cost_usd"] == 0.5  # the cost is still computed
    assert priced_on, "the streaming attempt computed no cost"
    assert all(ident != loop_thread for ident in priced_on), (
        "the SQLite pricing read ran on the event-loop thread"
    )