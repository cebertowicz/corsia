"""A native turn whose ending can't be prepared still ends in one saved error.

Drives the real ``run_tracked_turn``, provider loop and Step handler on a real
database. Only the model call, context upkeep and the step that fails are replaced.
"""
from __future__ import annotations

import pytest

from tests import native_tool_result_lab as tray

pytestmark = pytest.mark.usefixtures("signed_in_defaults")  # a harness turn needs a signed-in Default: no ambient login


@pytest.fixture
def lab(tmp_path, monkeypatch, isolated_db):
    lab = tray.install(tmp_path, monkeypatch)
    yield lab
    lab.db.close()


def _fail(*_args, **_kwargs):
    raise RuntimeError("the ending could not be prepared")


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["restart recovery", "completed turn"])
async def test_a_failure_before_the_ending_is_handed_over_saves_the_error(lab, monkeypatch, ending):
    from core import native_turn_runtime, step_handler, turn_iteration, turn_provider_call
    from core.agent import CORSIAAgent
    from core.native_turn_control import TurnCancelEvent
    from infra import state
    from infra.database import get_db
    from llm.router import LLMResponse

    frames, turn_ends = [], []
    agent = CORSIAAgent(workspace=lab.tmp_path)
    handle = TurnCancelEvent()
    handle.bind_turn_identity(lab.identity)

    async def broadcast(frame):
        frames.append(frame)

    async def record_turn_end(*_args, **kwargs):
        turn_ends.append(kwargs.get("outcome"))

    async def call_llm(*_args, **_kwargs):
        if ending == "completed turn":
            return LLMResponse(content="done"), False
        handle.restart_pending = True  # the restart's time limit ends the turn mid-call
        handle.set()
        return None, False

    async def no_upkeep(**_kwargs):
        return None

    async def run_turn(*, agent, thread_id, on_step, cancel_event, model, **_kwargs):
        loop_state = turn_iteration._IterationState(
            messages=[{"role": "user", "content": "go"}], context_usage={}, tool_definitions=[],
            context_identity=None, fit_ledger=None, fit_current_input=None,
            checkpoint_source_messages=[], turn_model=model,
        )
        await turn_iteration._run_loop(
            agent, loop_state, thread_id, model, {}, cancel_event, on_step,
            None, None, None, lab.identity, None,
        )

    monkeypatch.setattr(turn_provider_call, "call_llm", call_llm)
    monkeypatch.setattr(turn_iteration.iteration_context, "maintain_native_checkpoint", no_upkeep)
    monkeypatch.setattr(native_turn_runtime, "run_turn_with_steps", run_turn)
    monkeypatch.setattr(step_handler, "record_turn_end_logged", record_turn_end)
    if ending == "completed turn":
        monkeypatch.setattr(turn_iteration, "freeze_idle_receipt", _fail)
    else:
        monkeypatch.setattr("automation.restart_wakes.register_hard_recovery", _fail)

    handler = step_handler.StepHandler("thread-1", {"model": "test/model"}, broadcast, lab.identity.turn_id)
    handler.bind_turn_identity(lab.identity)
    turn = native_turn_runtime.NativeTurn(
        agent=agent, thread_id="thread-1", content="", model="test/model", turn_provider={},
        handler=handler, cancel_event=handle, identity=lab.identity,
    )
    state._active_turns["thread-1"] = handle
    with pytest.raises(RuntimeError, match="could not be prepared"):
        await native_turn_runtime.run_tracked_turn(turn)

    db = get_db()
    try:
        status = db.execute(
            "SELECT status FROM active_turns WHERE id=?", (lab.identity.turn_id,),
        ).fetchone()["status"]
        saved = [row["content"] for row in db.execute(
            "SELECT content FROM messages WHERE thread_id='thread-1' "
            "AND json_extract(metadata,'$.type')='llm_error'")]
    finally:
        db.close()
    assert status == "error"
    assert saved == ["the ending could not be prepared"]
    assert turn_ends == ["error"]  # recorded once, as an error; what that then does is stubbed here
    assert [f["type"] for f in frames if f["type"] in ("error", "turn_complete", "turn_cancelled")] == ["error"]
