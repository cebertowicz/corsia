"""A swallowed provider-cap ends its Turn as the errored cap it is.

Claude Code can close a Turn with no answer after its own ``rate_limit_event``
refused the window (the blank/synthetic "No response requested." close). The
shared provider-reset path already waits for the vendor's reset time instead
of re-running into the refusal; these tests pin that the observed refusal now
reaches that existing path, and that an ordinary text-less completed Turn
still gets only its plain liveness re-wake.
"""

from __future__ import annotations

import json
import stat
import sys
import textwrap
from types import SimpleNamespace

import pytest

from cc_runtime_fixtures import cc_target, feed_main_with_persisted_input
from tests.conftest import _wait

from automation import plan_liveness_terminal
from automation.turn_end_effects import PendingTurnEndEffects
from core.turn_core import TurnIdentity
from infra.database import get_db
from infra.thread_driver import finish_turn
from subagents import cc_runtime_events
from subagents.cc_accept import _bind_turn
from subagents.cc_event_context import CCEventContext
from subagents.cc_event_result import _result_metadata
from subagents.cc_swallowed_cap import SWALLOWED_CAP_ERROR, plan_error
from subagents.cc_runtime_state import _Live
from tests.event_routing_helpers import mk_session
from tests.test_plan_provider_reset import (
    _RESET,
    _start_selected_turn,
    _terminal_error,
    _wake,
)

# 2099-01-01T12:00:00+00:00 in epoch seconds, the shape a CC event carries.
_RESET_EPOCH = 4070952000

_RESULT = {
    "type": "result", "subtype": "success", "is_error": False,
    "result": "", "stop_reason": "end_turn", "duration_ms": 10, "num_turns": 2,
}


def _ctx(child_id: str = "swallowed-cap-thread") -> CCEventContext:
    return CCEventContext(
        live=_Live(session=None, parent_thread_id=None, name="swallowed-cap"),
        child_id=child_id,
        bcast=lambda *args: None,
        db=None,
    )


def _metadata(ev: dict, *, refused: str | None = None, apply_now: bool = False):
    ctx = _ctx()
    ctx.live.provider_refused_reset_at = refused
    return _result_metadata(
        ctx, ev,
        identity=SimpleNamespace(turn_id="turn-cap"),
        apply_now_interrupt_owns_result=apply_now,
    )


# Claude Code 2.1.325's own close (is_error true) and the same close read as completed.
@pytest.mark.parametrize("closed_in_error", [True, False])
def test_blank_result_after_refused_window_errors_as_swallowed_cap(closed_in_error):
    is_error, metadata = _metadata(dict(_RESULT, is_error=closed_in_error), refused=_RESET)
    assert is_error is True
    assert metadata["is_error"] is True
    assert metadata["cause"] == "usageLimitExceeded"
    assert metadata.get("cause_kind") == "usage_limit"
    # The row carries the held reset, and the plan error is read from the same row.
    assert metadata.get("resets_at") == _RESET
    assert plan_error("", metadata) == SWALLOWED_CAP_ERROR


def test_unrelated_blank_failure_keeps_its_text_without_refusal():
    is_error, metadata = _metadata(dict(_RESULT, is_error=True))
    assert is_error is True
    assert metadata.get("cause") != "usageLimitExceeded"
    assert "resets_at" not in metadata
    assert plan_error("", metadata) == ""


def test_refusal_never_carries_into_the_next_turn():
    """A refusal held on a Turn that ended without its own result (preempt, Stop,
    release) or that arrived between Turns never flips the next Turn's blank close."""
    ctx = _ctx()
    _bind_turn(ctx.live, None, TurnIdentity("turn-1", 1))
    ctx.live.provider_refused_reset_at = _RESET
    _bind_turn(ctx.live, None, TurnIdentity("turn-2", 2))
    is_error, metadata = _result_metadata(
        ctx, dict(_RESULT),
        identity=SimpleNamespace(turn_id="turn-2"),
        apply_now_interrupt_owns_result=False,
    )
    assert is_error is False
    assert metadata["is_error"] is False
    assert "cause" not in metadata


def test_blank_result_without_refusal_stays_completed():
    is_error, metadata = _metadata(dict(_RESULT))
    assert is_error is False
    assert metadata["is_error"] is False


def test_answered_result_after_refusal_stays_completed():
    ev = dict(_RESULT, result="Here is the finished answer.")
    is_error, _metadata_out = _metadata(ev, refused=_RESET)
    assert is_error is False


def test_interrupted_blank_result_after_refusal_is_not_flipped():
    is_error, metadata = _metadata(
        dict(_RESULT, stop_reason="interrupted"), refused=_RESET, apply_now=True,
    )
    assert is_error is False
    assert metadata.get("cause") == "superseded_by_input"


@pytest.mark.asyncio
async def test_refused_event_records_reset_time_on_live(monkeypatch):
    async def fake_run(*args, **kwargs):
        return False

    monkeypatch.setattr(cc_runtime_events, "run_in_db", fake_run)
    ctx = _ctx()
    await cc_runtime_events._on_rate_limit(ctx, {
        "kind": "rate_limit",
        "rate_limit_info": {
            "status": "rejected", "rateLimitType": "five_hour",
            "utilization": 1.0, "resetsAt": _RESET_EPOCH,
        },
    })
    assert ctx.live.provider_refused_reset_at == _RESET
    # A later allowed observation never clears the Turn's held refusal; only
    # the blank closing result reads it, and a real answer stays completed.
    await cc_runtime_events._on_rate_limit(ctx, {
        "kind": "rate_limit",
        "rate_limit_info": {"status": "allowed", "rateLimitType": "five_hour"},
    })
    assert ctx.live.provider_refused_reset_at == _RESET


@pytest.mark.asyncio
async def test_swallowed_cap_terminal_arms_one_reset_wake(isolated_db):
    """The cap-shaped terminal the gate produces arms the reset wait, once."""
    thread_id = mk_session("swallowed-cap")
    _start_selected_turn(thread_id, "cap-turn")
    _terminal_error(thread_id, "cap-turn", error=SWALLOWED_CAP_ERROR, clears_at=_RESET)
    wake = _wake(thread_id)
    assert wake is not None
    assert wake["provider_reset_at"] == _RESET
    assert wake["provider_reset_turn_id"] == "cap-turn"
    assert wake["deadline"] == _RESET


_FAKE_SWALLOWED = textwrap.dedent(
    '''\
    #!{python}
    import sys, json
    def emit(o):
        sys.stdout.write(json.dumps(o) + "\\n"); sys.stdout.flush()
    emit({{"type":"system","subtype":"init","session_id":"fake","model":"m","tools":[],"mcp_servers":[],"cwd":"."}})
    sys.stdin.readline()
    emit({{"type":"rate_limit_event","rate_limit_info":{{"status":"rejected","rateLimitType":"five_hour","resetsAt":{reset}}}}})
    emit({{"type":"assistant","message":{{"content":[{{"type":"text","text":"No response requested."}}]}}}})
    emit({{"type":"result","subtype":"success","is_error":{is_error},"result":{result},"total_cost_usd":0.0,"num_turns":1,"stop_reason":"stop_sequence"}})
    '''
)


# Claude Code 2.1.325's own close for its 429 fallback is the first shape: the
# engine latches the "No response requested." API-error message, blanks that
# placeholder, and emits success/is_error true/result "". The second shape is
# the same close read as completed; the third is an unrelated failure.
@pytest.mark.asyncio
@pytest.mark.parametrize(("is_error", "result", "expected_error"), [
    (True, "", SWALLOWED_CAP_ERROR),
    (False, "", SWALLOWED_CAP_ERROR),
    (True, "Fatal error: something went wrong", "Fatal error: something went wrong"),
])
async def test_refused_window_then_closing_result_reaches_reset_path(
    main_db, tmp_path, monkeypatch, is_error, result, expected_error,
):
    import subagents.cc_event_result as cc_event_result
    import subagents.cc_runtime as rt

    fake = tmp_path / "fake_claude_swallowed_cap"
    fake.write_text(_FAKE_SWALLOWED.format(
        python=sys.executable, reset=_RESET_EPOCH,
        is_error=is_error, result=json.dumps(result),
    ))
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    ends: list[dict] = []

    async def capture(thread_id, **outcome):
        ends.append({"thread_id": thread_id, **outcome})

    monkeypatch.setattr(cc_event_result, "record_external_turn_end", capture)
    casts: list[tuple[str, dict]] = []
    await feed_main_with_persisted_input(
        "main-1", "go on", binary=str(fake),
        target=cc_target("opus"),
        claude_dir=str(tmp_path / "empty-home"),
        broadcast=lambda sid, m: casts.append((sid, m)),
    )
    assert await _wait(lambda: any(m.get("type") == "turn_complete" for _, m in casts))
    assert await _wait(lambda: bool(ends))
    await rt.retire("main-1")

    assert len(ends) == 1
    assert ends[0]["outcome"] == "error"
    assert ends[0]["error"] == expected_error
    assert ends[0]["clears_at"] == _RESET


def _terminal_completed(thread_id: str, turn_id: str):
    db = get_db()
    finish_turn(
        turn_id,
        outcome="completed",
        ended_at="2099-01-01T11:01:00+00:00",
        successor_turn_id=f"{turn_id}-next",
        boot_epoch="provider-reset-test",
        db=db,
    )
    return plan_liveness_terminal.on_thread_turn_complete(
        thread_id, outcome="completed", turn_id=turn_id, db=db,
        effects=PendingTurnEndEffects(),
    )


@pytest.mark.asyncio
async def test_textless_completed_turn_gets_plain_rewake_without_reset(isolated_db):
    """F2: a text-less completed Turn with its actionable leaf re-wakes plainly.

    No provider-reset state is fabricated for it: only an observed refusal
    arms one, so a completed Turn never clears one wrongly either — the
    swallowed cap no longer reaches this branch at all.
    """
    thread_id = mk_session("textless-completed")
    _start_selected_turn(thread_id, "plain-turn")
    _terminal_completed(thread_id, "plain-turn")
    wake = _wake(thread_id)
    assert wake is not None
    assert wake["deadline"] is not None
    assert wake["provider_reset_at"] is None
