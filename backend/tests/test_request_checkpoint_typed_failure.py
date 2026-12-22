"""request_checkpoint says when no checkpoint was requested, though its refusals don't start with "Error".

Before corsia#4149's typed verdict, the prefix rule read "Not enough new material…" or
"Checkpoint request failed…" as done. Each refusal now reports failed itself, with its own
next step and no generic hint. A checkpoint already in progress for the thread is what the call
asked for, so it still reads done.
"""

from __future__ import annotations

from dataclasses import asdict, replace

import pytest

from infra.tool_result_errors import is_error_result, reported_failure
from tests.test_agent_checkpoint_tool import THREAD, _provider, _request, _seed

_HINT = "Analyze the error above"


async def _call(monkeypatch, reason: str = "phase complete") -> str:
    """One call through ``ToolRegistry.execute`` from ``THREAD``; the reply reminder is faked."""
    from tools.registry import ToolRegistry
    from tools.request_checkpoint import RequestCheckpointTool

    registry = ToolRegistry()
    registry.register(RequestCheckpointTool())

    async def _context(self):
        return {"id": THREAD, "project_id": None}, None

    async def _reminder(result, _name, _params):
        return result

    monkeypatch.setattr(ToolRegistry, "_load_thread_context", _context)
    monkeypatch.setattr("tools.registry.remind_current_turn", _reminder)
    return await registry.execute("request_checkpoint", {"reason": reason})


def _external(monkeypatch, prepare) -> None:
    """No live native runtime, so admission goes through ``prepare_external_checkpoint``."""
    from core import checkpoint_agent_admission
    from tools import request_checkpoint

    async def no_native():
        return None

    monkeypatch.setattr(request_checkpoint, "_emit", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("core.agent_checkpoint_runtime.prepare_native_agent_checkpoint", no_native)
    monkeypatch.setattr(checkpoint_agent_admission, "prepare_external_checkpoint", prepare)


def _record(request):
    from core.checkpoint_types import CheckpointRecord

    return CheckpointRecord(
        generation_order=2, status="running", continuity_base_revision=0,
        continuity_base_snapshot_json="[]", raw_result=None,
        continuity_snapshot_json=None, artifact_snapshot_json=None,
        plan_status_snapshot_json=None, through_at=None, usage_json=None,
        error=None, captured_at=None, installed_at=None, ended_at=None, **asdict(request),
    )


@pytest.mark.asyncio
async def test_a_refused_checkpoint_reads_failed_with_its_own_next_step(isolated_db, monkeypatch):
    from core.checkpoint_agent_admission import CheckpointNotReady

    _seed()

    async def below(*_args, **_kwargs):
        raise CheckpointNotReady("short", reason_key="below_minimum", foldable_tokens=12, threshold_tokens=32_768)

    _external(monkeypatch, below)

    result = await _call(monkeypatch)

    assert result == (
        "Not enough new material to be worth a paid checkpoint (12 of 32,768 tokens since the last "
        "checkpoint). Keep working; automatic checkpoints still apply."
    )  # the text is unchanged, and no hint contradicts "Keep working"
    assert reported_failure(result) is True and is_error_result(result)


@pytest.mark.asyncio
async def test_no_sealed_boundary_reads_failed(isolated_db, monkeypatch):
    _seed()

    async def none(*_args, **_kwargs):
        return None

    _external(monkeypatch, none)

    result = await _call(monkeypatch)

    assert result == "Nothing new is sealed since the last checkpoint. Finish a turn first."
    assert reported_failure(result) is True and is_error_result(result)


@pytest.mark.parametrize("reason_key", ["target_unavailable", "model_unavailable"])
@pytest.mark.asyncio
async def test_an_unavailable_model_reads_failed(isolated_db, monkeypatch, reason_key):
    from core.checkpoint_agent_admission import CheckpointNotReady

    _seed()

    async def unavailable(*_args, **_kwargs):
        raise CheckpointNotReady("no model", reason_key=reason_key)

    _external(monkeypatch, unavailable)

    result = await _call(monkeypatch)

    assert result == "This thread's model is unavailable, so a checkpoint cannot run now."
    assert reported_failure(result) is True and is_error_result(result)
    assert _HINT not in result


@pytest.mark.asyncio
async def test_a_failed_request_reads_failed(isolated_db, monkeypatch):
    from core import checkpoint_runtime

    _seed()

    async def external(*_args, **_kwargs):
        return _request(), _provider()

    async def broken(*_args):
        raise RuntimeError("store unavailable")

    _external(monkeypatch, external)
    monkeypatch.setattr(checkpoint_runtime, "request_checkpoint", broken)

    result = await _call(monkeypatch)

    assert result == "Checkpoint request failed. Continue working; the server recorded the failure."
    assert reported_failure(result) is True and is_error_result(result)


@pytest.mark.asyncio
async def test_a_checkpoint_whose_model_account_is_limited_reads_failed(isolated_db, monkeypatch):
    from core import checkpoint_runtime
    from core.checkpoint_types import CheckpointTargetLimited

    _seed()

    async def external(*_args, **_kwargs):
        return _request(), _provider()

    async def limited(*_args):
        # The fold gate found the target's account limited; no provider call was made.
        raise CheckpointTargetLimited.__new__(CheckpointTargetLimited)

    _external(monkeypatch, external)
    monkeypatch.setattr(checkpoint_runtime, "request_checkpoint", limited)

    result = await _call(monkeypatch)

    assert result == "Checkpoint is not available right now. Continue working and try after a later boundary."
    assert reported_failure(result) is True and is_error_result(result)
    assert _HINT not in result


@pytest.mark.asyncio
async def test_a_checkpoint_already_in_progress_reads_done(isolated_db, monkeypatch):
    from core import checkpoint_runtime

    _seed()
    request = _request()

    async def external(*_args, **_kwargs):
        return request, _provider()

    async def coalesce(*_args):
        return _record(replace(request, id="already-running"))

    _external(monkeypatch, external)
    monkeypatch.setattr(checkpoint_runtime, "request_checkpoint", coalesce)

    result = await _call(monkeypatch)

    assert result == "A checkpoint is already in progress for this thread."
    assert reported_failure(result) is not True and not is_error_result(result)


@pytest.mark.asyncio
async def test_a_started_checkpoint_reads_done(isolated_db, monkeypatch):
    from core import checkpoint_runtime

    _seed()
    request = _request()

    async def external(*_args, **_kwargs):
        return request, _provider()

    async def start(*_args):
        return _record(request)

    _external(monkeypatch, external)
    monkeypatch.setattr(checkpoint_runtime, "request_checkpoint", start)

    result = await _call(monkeypatch)

    assert result.startswith("Checkpoint requested. It summarizes history through the last completed turn")
    assert not is_error_result(result)


@pytest.mark.asyncio
async def test_an_error_answer_keeps_failing_and_gets_the_hint(isolated_db, monkeypatch):
    # The thread has no row, so its user can't be resolved: an existing "Error: …" answer.
    _external(monkeypatch, None)

    result = await _call(monkeypatch)

    assert result.startswith("Error: request_checkpoint could not authorize the calling thread.\n\n[" + _HINT)
    assert is_error_result(result)


@pytest.mark.asyncio
async def test_a_blank_reason_keeps_failing_and_gets_the_hint(isolated_db, monkeypatch):
    result = await _call(monkeypatch, reason="   ")

    assert result.startswith("Error: reason must contain at least one non-whitespace character.\n\n[" + _HINT)
    assert is_error_result(result)
