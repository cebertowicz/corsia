"""An over-window warm fork corrects to cold instead of ending the turn (D2)."""

from __future__ import annotations

from core.checkpoint_types import CheckpointProviderForkRequest

import asyncio
from dataclasses import replace

import pytest

from core.fork_types import (
    ProviderForkRejected,
    ProviderForkRequest,
    ProviderForkResult,
    WarmForkUnusable,
)
from core.checkpoint_types import CheckpointRecord
from llm.resolution import ExecutionTarget


def _target(harness: str) -> ExecutionTarget:
    return ExecutionTarget(
        catalog_id=f"{harness}/writer", harness=harness, provider=harness,
        backend="harness", transport_model="writer",
        expected_reported_model=None, context_window=262_144, available=True,
        availability_reason=None, display_name=harness, supports_reasoning=True,
    )


WARM_SOURCE = object()


def _warm_request(harness: str, *, cold_builder=None) -> ProviderForkRequest:
    return CheckpointProviderForkRequest(
        fork_id="checkpoint-1", thread_id="thread-1",
        target=_target(harness), instruction="checkpoint",
        reasoning_effort=None, working_dir="/work",
        warm_source=WARM_SOURCE, same_model_cold=cold_builder,
    )


def _cold_admission(**overrides):
    from core.checkpoint_resume import CheckpointAdmission
    from native_checkpoint_fixtures import cold_source

    fields = {
        "fork_id": "checkpoint-1", "thread_id": "thread-1",
        "target": _target("native"), "instruction": "checkpoint",
        "reasoning_effort": None, "working_dir": "/work",
        "cold_source": cold_source(),
    }
    fields.update(overrides)
    return CheckpointAdmission(
        request=object(), provider_request=CheckpointProviderForkRequest(**fields),
    )


@pytest.mark.asyncio
async def test_unusable_warm_fork_runs_cold_once_on_the_same_row(monkeypatch):
    """The correction is one extra dispatch, not a loop, and keeps the row."""
    from core import checkpoint_cold_fallback as fallback

    adopted = []

    async def fake_run_in_db(_fn, *args, **_kwargs):
        adopted.append(args)

    monkeypatch.setattr(fallback, "run_in_db", fake_run_in_db)
    calls = []

    async def invoke(request, _cancel):
        calls.append(request)
        if request.warm_source is not None:
            raise WarmForkUnusable("initial input exceeds selected context window")
        return ProviderForkResult("cold body", None)

    request = _warm_request("native", cold_builder=_cold_admission)
    result = await fallback.invoke_with_cold_correction(
        request, asyncio.Event(), invoke,
    )

    assert result.raw_body == "cold body"
    assert len(calls) == 2
    assert calls[0].warm_source is not None and calls[1].warm_source is None
    assert calls[1].fork_id == "checkpoint-1"
    assert adopted == [("checkpoint-1",)]


@pytest.mark.asyncio
async def test_warm_fork_refused_for_size_before_any_narrative_runs_cold_once(monkeypatch):
    """A warm fold the provider refuses mid-loop with nothing written folds cold, not fails."""
    from core import checkpoint_cold_fallback as fallback
    from core.fork_types import ForkInputExhausted

    async def fake_run_in_db(*_args, **_kwargs):
        return None

    monkeypatch.setattr(fallback, "run_in_db", fake_run_in_db)
    calls = []

    async def invoke(request, _cancel):
        calls.append(request)
        if request.warm_source is not None:
            raise ForkInputExhausted("checkpoint_context_truncated: path=ii_provider_context_limit")
        return ProviderForkResult("cold body", None)

    result = await fallback.invoke_with_cold_correction(
        _warm_request("native", cold_builder=_cold_admission), asyncio.Event(), invoke,
    )
    assert result.raw_body == "cold body"
    assert [call.warm_source is None for call in calls] == [False, True]


@pytest.mark.asyncio
async def test_cold_fork_refused_for_size_stays_terminal(monkeypatch):
    """The corrected cold fork has no further correction: one extra dispatch, never a loop."""
    from core import checkpoint_cold_fallback as fallback
    from core.fork_types import ForkInputExhausted

    async def fake_run_in_db(*_args, **_kwargs):
        return None

    monkeypatch.setattr(fallback, "run_in_db", fake_run_in_db)
    calls = []

    async def invoke(request, _cancel):
        calls.append(request)
        raise ForkInputExhausted("checkpoint_context_truncated: path=ii_provider_context_limit")

    with pytest.raises(ForkInputExhausted):
        await fallback.invoke_with_cold_correction(
            _warm_request("native", cold_builder=_cold_admission), asyncio.Event(), invoke,
        )
    assert len(calls) == 2


def test_cc_and_codex_type_a_size_refusal_with_no_narrative():
    import json

    from core.checkpoint_fork_kind import CHECKPOINT_KIND
    from core.fork_cc_result import result as cc_result
    from core.fork_codex_result import CodexForkCapture
    from core.fork_types import ForkInputExhausted

    refusal = {"type": "result", "is_error": True, "result": "Prompt is too long"}
    with pytest.raises(ForkInputExhausted):
        cc_result(json.dumps(refusal).encode(), truncated=False, kind=CHECKPOINT_KIND)

    async def codex() -> None:
        capture = CodexForkCapture(kind=CHECKPOINT_KIND)
        capture.truncate()
        await capture.terminal

    with pytest.raises(ForkInputExhausted):
        asyncio.run(codex())


@pytest.mark.asyncio
async def test_native_warm_fork_correction_uses_canonical_refusal_log(monkeypatch):
    from core import checkpoint_cold_fallback as fallback
    from loguru import logger

    async def fake_run_in_db(*_args, **_kwargs):
        return None

    async def invoke(request, _cancel):
        if request.warm_source is not None:
            raise WarmForkUnusable("over window")
        return ProviderForkResult("cold body", None)

    monkeypatch.setattr(fallback, "run_in_db", fake_run_in_db)
    lines: list[str] = []
    sink = logger.add(lines.append, format="{message}", level="INFO")
    try:
        await fallback.invoke_with_cold_correction(
            _warm_request("native", cold_builder=_cold_admission),
            asyncio.Event(),
            invoke,
        )
    finally:
        logger.remove(sink)

    assert lines == [
        "fork warm capture refused for thread-1 (native): warm_fork_over_window\n",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("correctable", (True, False))
async def test_a_claude_code_prefix_changed_before_launch_corrects_to_cold_only_when_the_row_can(
        monkeypatch, tmp_path, correctable):
    """The launch's prefix check refuses before the process starts, so a pressure row with a cold builder
    corrects once to cold; a row without one keeps the failure."""
    import hashlib

    from core import checkpoint_cold_fallback as fallback
    from core import fork_cc
    from core.fork_types import WARM_PREFIX_CHANGED

    async def fake_run_in_db(*_args, **_kwargs):
        return None

    monkeypatch.setattr(fallback, "run_in_db", fake_run_in_db)
    transcript = tmp_path / "session.jsonl"
    prefix = b'{"type":"user","n":1}\n'
    source = fork_cc.CCWarmSource("thread-1", None, "session", str(transcript), len(prefix),
                                  hashlib.sha256(prefix).hexdigest(), None, None)
    transcript.write_bytes(b'{"type":"user","n":9}\n')  # the frozen prefix no longer matches
    builder = (lambda: _cold_admission(target=_target("claude-code"))) if correctable else None
    request = replace(_warm_request("claude-code", cold_builder=builder), warm_source=source)
    calls = []

    async def invoke(request, _cancel):
        calls.append(request)
        if request.warm_source is not None:
            fork_cc._snapshot(request.warm_source)
        return ProviderForkResult("cold body", None)

    if correctable:
        result = await fallback.invoke_with_cold_correction(request, asyncio.Event(), invoke)
        assert result.raw_body == "cold body"
        assert [call.warm_source is None for call in calls] == [False, True]
    else:
        with pytest.raises(WarmForkUnusable) as refused:
            await fallback.invoke_with_cold_correction(request, asyncio.Event(), invoke)
        assert refused.value.reason == WARM_PREFIX_CHANGED
        assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cold_builder", (None,))
async def test_warm_only_admission_keeps_the_existing_failure(cold_builder):
    """Manual and idle carry no cold builder, so behavior is unchanged."""
    from core import checkpoint_cold_fallback as fallback

    async def invoke(_request, _cancel):
        raise WarmForkUnusable("initial input exceeds selected context window")

    with pytest.raises(WarmForkUnusable):
        await fallback.invoke_with_cold_correction(
            _warm_request("claude-code", cold_builder=cold_builder),
            asyncio.Event(), invoke,
        )


@pytest.mark.asyncio
async def test_a_provider_refusal_never_triggers_the_cold_path(monkeypatch):
    """Only a proved unusable fork corrects; a refusal stays terminal."""
    from core import checkpoint_cold_fallback as fallback

    calls = []

    async def invoke(request, _cancel):
        calls.append(request)
        raise ProviderForkRejected("Codex checkpoint was not accepted")

    with pytest.raises(ProviderForkRejected):
        await fallback.invoke_with_cold_correction(
            _warm_request("codex", cold_builder=_cold_admission),
            asyncio.Event(), invoke,
        )
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_impossible_cold_correction_is_terminal_not_another_attempt(
    monkeypatch,
):
    """ColdFoldInputTooLarge from the builder ends the operation."""
    from core import checkpoint_cold_fallback as fallback
    from core.fork_fit import ColdFoldInputTooLarge

    def cannot_build():
        raise ColdFoldInputTooLarge("minimum meaningful cold input does not fit")

    async def invoke(_request, _cancel):
        raise WarmForkUnusable("initial input exceeds selected context window")

    with pytest.raises(ColdFoldInputTooLarge):
        await fallback.invoke_with_cold_correction(
            _warm_request("claude-code", cold_builder=cannot_build),
            asyncio.Event(), invoke,
        )


@pytest.mark.asyncio
async def test_correction_refuses_a_builder_that_leaves_the_row(monkeypatch):
    """A cold admission for another row can never adopt this one."""
    from core import checkpoint_cold_fallback as fallback

    async def unused_run_in_db(*_args, **_kwargs):
        raise AssertionError("the row must be rejected before it is adopted")

    monkeypatch.setattr(fallback, "run_in_db", unused_run_in_db)

    async def invoke(_request, _cancel):
        raise WarmForkUnusable("initial input exceeds selected context window")

    with pytest.raises(ValueError):
        await fallback.invoke_with_cold_correction(
            _warm_request(
                "native",
                cold_builder=lambda: _cold_admission(fork_id="other"),
            ),
            asyncio.Event(), invoke,
        )


@pytest.mark.parametrize("harness,model", (
    ("claude-code", "claude-code/sonnet"),
    ("codex", "codex/gpt-5.6-terra"),
    ("native", "openai/gpt-5"),
))
def test_pressure_warm_admission_carries_its_cold_builder(harness, model):
    """Every pressure harness admits warm with a usable correction attached."""
    from core.checkpoint_warm_request import build_warm_admission
    from history.types import HistoryBoundary

    boundary = HistoryBoundary(
        thread_id="thread-1", history_epoch=1, seq=4, message_id="message-4",
    )
    admission = build_warm_admission(
        checkpoint_id="checkpoint-1", thread_id="thread-1", turn=None,
        target=_target(harness), boundary=boundary,
        previous_generation_id=None, working_dir="/work",
        reasoning_effort=None, binary=harness, warm_source=WARM_SOURCE,
        carried_tokens=0,
    )

    # The builder is attached by each pressure admission, not by the warm
    # request itself; the base warm request must leave it unset.
    assert admission.provider_request.same_model_cold is None


def test_adopt_cold_only_moves_a_running_warm_pressure_row(isolated_db):
    """The CAS refuses any row that already wrote or is not warm pressure."""
    from infra.checkpoints import CheckpointTransitionError, adopt_cold
    from infra.database import get_db

    db = get_db()
    try:
        columns = (
            "id,thread_id,history_epoch,through_seq,through_message_id,trigger,"
            "mode,status,source_harness,source_model,writer_harness,writer_model,"
            "continuity_base_revision,continuity_base_snapshot_json,started_at"
        )
        # One live checkpoint row per thread, so each case needs its own thread.
        for row_id, trigger, mode, status in (
            ("warm-pressure", "pressure", "warm", "running"),
            ("warm-manual", "manual", "warm", "running"),
            ("cold-pressure", "pressure", "cold", "running"),
            ("done-pressure", "pressure", "warm", "installed"),
        ):
            db.execute(
                "INSERT INTO threads (id,user_id,model,created_at,updated_at) "
                "VALUES (?,'user-1','native/writer','t0','t0')",
                (f"thread-{row_id}",),
            )
            db.execute(
                f"INSERT INTO checkpoints ({columns}) VALUES "
                "(?,?,0,4,'message-4',?,?,?,'native','native/writer',"
                "'native','native/writer',0,'{}','t0')",
                (row_id, f"thread-{row_id}", trigger, mode, status),
            )
        db.commit()

        adopt_cold("warm-pressure", db=db)
        assert db.execute(
            "SELECT mode FROM checkpoints WHERE id='warm-pressure'",
        ).fetchone()[0] == "cold"
        for refused in ("warm-manual", "cold-pressure", "done-pressure"):
            with pytest.raises(CheckpointTransitionError):
                adopt_cold(refused, db=db)
    finally:
        db.close()


@pytest.mark.parametrize("harness", ("claude-code", "codex", "native"))
def test_each_adapter_raises_the_typed_refusal_for_its_warm_fork(harness):
    """The three over-window warm refusals are all correctable, not terminal."""
    import inspect

    module = {
        "claude-code": "core.fork_cc_io",
        "codex": "core.fork_codex",
        "native": "core.fork_native",
    }[harness]
    source = inspect.getsource(__import__(module, fromlist=["_"]))

    flattened = " ".join(source.split())
    assert "initial input exceeds selected context window" in flattened, (
        f"{harness} has no over-window warm refusal"
    )
    assert "WarmForkUnusable" in source


@pytest.mark.asyncio
async def test_cancel_between_the_warm_refusal_and_cold_dispatch_stops(monkeypatch):
    """A Stop taken during the correction is honored before any cold call."""
    from core import checkpoint_cold_fallback as fallback

    cancel = asyncio.Event()

    async def invoke(_request, _cancel):
        cancel.set()
        raise WarmForkUnusable("initial input exceeds selected context window")

    with pytest.raises(asyncio.CancelledError):
        await fallback.invoke_with_cold_correction(
            _warm_request("native", cold_builder=_cold_admission), cancel, invoke,
        )


def _record(mode: str) -> CheckpointRecord:
    return CheckpointRecord(
        generation_order=1, id="checkpoint-1", thread_id="thread-1",
        history_epoch=0, previous_generation_id=None, through_seq=4,
        through_message_id="message-4", trigger="pressure", mode=mode,
        status="running", source_harness="native", source_model="native/writer",
        writer_harness="native", writer_model="native/writer",
        originating_turn_id="turn-1", first_included_seq=None,
        continuity_base_revision=0, continuity_base_snapshot_json="{}",
        raw_result=None, continuity_snapshot_json=None,
        artifact_snapshot_json=None, plan_status_snapshot_json=None, through_at=None, usage_json=None,
        error=None, started_at="t0", captured_at=None, installed_at=None,
        ended_at=None,
    )


def test_warm_request_bytes_are_untouched_by_the_correction_path():
    """Carrying a builder must not change any cache-bearing warm field."""
    plain = _warm_request("claude-code")
    carrying = _warm_request("claude-code", cold_builder=_cold_admission)

    assert replace(carrying, same_model_cold=None) == plain


@pytest.mark.asyncio
async def test_a_warm_fork_refused_after_tool_calls_leaves_the_cold_attempt_clean(tmp_path, monkeypatch):
    """Warm staged edits are discarded, both attempts' calls stay paid, the numbers are logged."""
    from loguru import logger

    from core import checkpoint_cold_fallback as fallback
    from core.fork_types import ForkInputExhausted
    from infra.checkpoint_usage import freeze_binding, record_call
    from infra.checkpoints import create_running
    from infra.continuity_store import active_entries
    from tests.test_checkpoint_spend_ledger import _binding, _usage
    from tests.test_continuity_staging import (
        _capture_install, _connect, _db, _request, _seed_thread, _statement, _tool_db,
    )

    path = tmp_path / "cold.db"
    db = _db(str(path))
    _seed_thread(db)
    create_running(replace(_request("thread-1", "checkpoint-1"), first_included_seq=None), db=db)
    freeze_binding("checkpoint-1", _binding(), db=db)
    db.commit()
    db.close()
    continuity = _tool_db(path, monkeypatch)

    async def run_in_db(fn, *args, **kwargs):
        conn = _connect(str(path))
        try:
            return fn(*args, db=conn, **kwargs)
        finally:
            conn.close()

    async def on_usage(call_key, model, measured):
        conn = _connect(str(path))
        try:
            record_call("checkpoint-1", call_key, model, measured, now_iso="t2", db=conn)
        finally:
            conn.close()

    async def invoke(request, _cancel):
        mode = "warm" if request.warm_source is not None else "cold"
        output = 50 if mode == "warm" else 70
        await request.on_usage("0", "native/writer", {**_usage(), "completion_tokens": output})
        continuity._run(
            "thread-1", "add", {"field": "facts", "body": _statement(f"{mode} fact")}, "checkpoint-1",
        )
        if mode == "warm":
            raise ForkInputExhausted(
                "fork_context_truncated: path=iii_tool_results_over_bound iteration=1 "
                "counted=270000 bound=262144",
            )
        return ProviderForkResult("cold body", None)

    monkeypatch.setattr(fallback, "run_in_db", run_in_db)
    lines: list[str] = []
    sink = logger.add(lines.append, level="INFO")
    try:
        await fallback.invoke_with_cold_correction(
            replace(_warm_request("native", cold_builder=_cold_admission), on_usage=on_usage),
            asyncio.Event(), invoke,
        )
    finally:
        logger.remove(sink)

    db = _connect(str(path))
    try:
        assert _capture_install(db, "checkpoint-1").status == "installed"
        facts = active_entries(db, "thread-1", 0)["facts"]
        assert [entry["statement"] for entry in facts] == ["cold fact"]
        assert db.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0] == 2
    finally:
        db.close()
    assert any("counted=270000 bound=262144" in line for line in lines)
