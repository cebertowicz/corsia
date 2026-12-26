"""Reads behind a settled tool result and a runtime status stay off the event loop."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

_TURN_ID = "11111111-1111-4111-8111-111111111111"


def _runs_on_the_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _seed_threads(*thread_ids: str) -> None:
    from infra.database import get_db

    db = get_db()
    try:
        for thread_id in thread_ids:
            db.execute(
                "INSERT INTO threads (id,user_id,model,created_at,updated_at) "
                "VALUES (?,'steve','native/test','t0','t0')",
                (thread_id,),
            )
        db.commit()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_a_settled_tool_result_reads_its_step_off_the_loop(isolated_db, monkeypatch):
    from core.turn_core import TurnIdentity
    from infra.database import get_db
    from subagents import cc_event_tool_settlement
    from subagents.cc_runtime_state import _Live
    from subagents.child_thread import persist_tool_use

    _seed_threads("cc-thread")
    db = get_db()
    try:
        step_id = persist_tool_use(
            "cc-thread", turn_id=_TURN_ID, tool_id="tool-1", name="Read",
            arguments={}, db=db,
        )
        db.commit()
    finally:
        db.close()
    identity = TurnIdentity(_TURN_ID, 1)
    live = _Live(session=None, parent_thread_id=None, name="cc", corsia_turn=identity)
    live.tool_names["tool-1"] = "Read"
    live.tool_step_ids["tool-1"] = step_id
    reads: list[bool] = []
    load = cc_event_tool_settlement.load_assistant_step_display

    def record(*args, **kwargs):
        reads.append(_runs_on_the_loop())
        return load(*args, **kwargs)

    async def observe(*_args, **_kwargs):
        return None

    monkeypatch.setattr(cc_event_tool_settlement, "load_assistant_step_display", record)
    monkeypatch.setattr(cc_event_tool_settlement, "observe_tool_result", observe)
    frames: list[dict] = []

    await cc_event_tool_settlement.settle_committed_tool_result(
        live=live, child_id="cc-thread", identity=identity,
        canonical=SimpleNamespace(
            provider_tool_call_id="tool-1", assistant_step_id=step_id,
            name="Read", content="contents", is_error=False,
        ),
        bcast=lambda _thread_id, payload: frames.append(payload),
    )

    assert reads == [False]
    assert [frame["type"] for frame in frames] == ["tool_done", "step_text"]
    assert frames[-1]["finalized_tool_ids"] == ["tool-1"]


@pytest.mark.asyncio
async def test_runtime_status_reads_the_running_turn_off_the_loop(isolated_db, monkeypatch):
    from core import turn_core
    from infra.database import get_db
    from infra.input_admission import accept_thread_input
    from infra.runtime_truth import read_runtime_truth
    from infra.thread_inputs import start_idle_turn

    _seed_threads("running-thread", "idle-thread")
    db = get_db()
    try:
        accept_thread_input(
            "running-thread", role="user", content="hello", intent="apply_now",
            message_id="input-1", db=db,
        )
        db.commit()
        assert start_idle_turn(
            "running-thread", turn_id=_TURN_ID, boot_epoch="boot-1",
            started_at="t1", db=db,
        ) is not None
        db.commit()
        rows = {
            row["id"]: dict(row) for row in db.execute("SELECT * FROM threads")
        }
    finally:
        db.close()
    reads: list[bool] = []
    select = turn_core._active_rows

    def record(*args, **kwargs):
        reads.append(_runs_on_the_loop())
        return select(*args, **kwargs)

    monkeypatch.setattr(turn_core, "_active_rows", record)

    running = await read_runtime_truth("running-thread", rows["running-thread"])
    idle = await read_runtime_truth("idle-thread", rows["idle-thread"])

    assert (running["busy"], idle["busy"]) == (True, False)
    assert reads == [False, False]

    reads.clear()
    supplied = await read_runtime_truth(
        "idle-thread", rows["idle-thread"], active_turn={"turn_id": _TURN_ID},
    )

    assert supplied["busy"] is True
    assert reads == []
