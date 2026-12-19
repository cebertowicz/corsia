"""Cold review-fork admission against real persisted reviewer histories."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from core.artifact_review_capture import ReviewForkFailure
from infra.queries import insert_message
from llm.resolution import ExecutionTarget
from test_doc_review_requests import request, review_env, stored, text_document


TARGET = ExecutionTarget(
    catalog_id="claude-code/fixture-cc",
    harness="claude-code",
    provider="claude-code",
    backend="cc",
    transport_model="fixture-cc",
    expected_reported_model="fixture-cc",
    context_window=262_144,
    available=True,
    availability_reason=None,
    display_name="Fixture CC",
    supports_reasoning=True,
)


def _turn(db, turn_id: str, status: str, *, messages: bool) -> None:
    db.execute(
        """INSERT INTO active_turns
           (id,thread_id,execution_epoch,model,status,started_at,ended_at,boot_epoch)
           VALUES (?, 'reviewer', 0, 'claude-code/fixture-cc', ?, ?, ?, 'boot')""",
        (turn_id, status, f"{turn_id}-start", f"{turn_id}-end" if status == "completed" else None),
    )
    if messages:
        insert_message(
            "reviewer", "user", f"{turn_id} user", {"turn_id": turn_id},
            msg_id=f"{turn_id}-user", db=db,
        )
        insert_message(
            "reviewer", "assistant", f"{turn_id} assistant", {"turn_id": turn_id},
            msg_id=f"{turn_id}-assistant", db=db,
        )
    db.commit()


def _prepare(monkeypatch, request_id: str, target: ExecutionTarget = TARGET):
    from core.artifact_review_runtime import _cold_request

    monkeypatch.setattr("llm.resolution.resolve_thread_target", lambda *_args, **_kwargs: target)
    monkeypatch.setattr("core.fork_render.fork_binary", lambda *_args, **_kwargs: "claude")
    return _cold_request(request_id)


@pytest.mark.asyncio
async def test_target_unavailable_records_failed_request_reason(review_env, monkeypatch, caplog):
    from core.artifact_review_runtime import start

    db, artifact_id = review_env
    row = request(db, artifact_id)
    with pytest.raises(ReviewForkFailure, match="target_unavailable"):
        _prepare(monkeypatch, row["id"], replace(
            TARGET, available=False, availability_reason="fixture unavailable",
        ))
    await start(row["id"])
    fallback = stored(db, row["id"])
    assert fallback["state"] == "failed" and fallback["reason"] == "target_unavailable"
    assert f"artifact review ended request_id={row['id']} reason=target_unavailable" in caplog.text


@pytest.mark.asyncio
async def test_run_exception_reaches_escalation_handler_log(review_env, monkeypatch, caplog):
    from core.artifact_review_runtime import _run

    db, artifact_id = review_env
    row = request(db, artifact_id)
    _turn(db, "completed", "completed", messages=True)
    prepared = _prepare(monkeypatch, row["id"])
    assert prepared is not None

    async def source(request, _kind):
        return request

    async def fail_bind(*_args, **_kwargs):
        raise RuntimeError("fixture bind failure")

    monkeypatch.setattr("core.fork_last_send.fork_request", source)
    from core.artifact_review_fork_kind import ARTIFACT_REVIEW_KIND

    monkeypatch.setattr("core.artifact_review_runtime.ARTIFACT_REVIEW_KIND",
                        replace(ARTIFACT_REVIEW_KIND, usage_binder=fail_bind))

    await _run(row["id"], prepared[1], asyncio.Event())

    assert f"artifact review ended request_id={row['id']} reason=provider_error:RuntimeError" in caplog.text
    assert "fixture bind failure" in caplog.text  # the traceback, not only the type name
    fallback = stored(db, row["id"])
    assert fallback["node_id"] is not None
    assert fallback["fork_id"] is None
    assert fallback["state"] == "failed" and fallback["reason"] == "provider_error:RuntimeError"


@pytest.mark.asyncio
async def test_unsubmitted_completed_review_logs_its_escalation_reason(review_env, caplog):
    from core.artifact_review_capture import review_end_handler

    db, artifact_id = review_env
    row = request(db, artifact_id)

    await review_end_handler(row["id"])

    assert (
        f"artifact review ended request_id={row['id']} "
        "reason=review_completed_without_submission"
    ) in caplog.text


def test_completed_history_with_running_successor_prepares_request(review_env, monkeypatch):
    db, artifact_id = review_env
    row = request(db, artifact_id)
    _turn(db, "completed", "completed", messages=True)
    _turn(db, "running", "running", messages=True)

    prepared = _prepare(monkeypatch, row["id"])

    assert prepared is not None


async def _no_sealed_boundary_falls_back(db, monkeypatch, row) -> None:
    """With no sealed boundary the request builds with no cold source; the reviewer has no last send to copy,
    so the review fails back to the reviewer's node under that reason and nothing launches."""
    launched = []

    async def invoke(request, _cancel, *, kind):
        launched.append(request)

    _row, prepared, no_cold = _prepare(monkeypatch, row["id"])
    assert prepared.cold_source is None and no_cold == "no_sealed_boundary"
    monkeypatch.setattr("core.fork_runtime.invoke_fork", invoke)
    await _start_review(row["id"], row["fork_id"])
    assert launched == []


@pytest.mark.asyncio
async def test_only_running_first_turn_falls_back_to_reviewer_node(review_env, monkeypatch, tmp_path):
    db, artifact_id = review_env
    text_document(db, artifact_id, tmp_path)
    row = request(db, artifact_id)
    _turn(db, "running", "running", messages=True)

    await _no_sealed_boundary_falls_back(db, monkeypatch, row)
    fallback = stored(db, row["id"])
    assert fallback["node_id"] is not None
    assert fallback["fork_id"] is None
    assert fallback["state"] == "failed" and fallback["reason"] == "no_sealed_boundary"


@pytest.mark.asyncio
async def test_no_turns_fall_back_to_reviewer_node(review_env, monkeypatch, tmp_path):
    db, artifact_id = review_env
    text_document(db, artifact_id, tmp_path)
    row = request(db, artifact_id)

    await _no_sealed_boundary_falls_back(db, monkeypatch, row)
    fallback = stored(db, row["id"])
    assert fallback["node_id"] is not None
    assert fallback["fork_id"] is None
    assert fallback["state"] == "failed" and fallback["reason"] == "no_sealed_boundary"


def _copies(monkeypatch, copy):
    """The reviewer's last send gives ``copy`` (a case name when no exact copy can be made); every launch is
    recorded, and the review's account binding and end are stood in for."""
    from core.artifact_review_fork_kind import ARTIFACT_REVIEW_KIND

    launched, ended = [], []

    async def last_send(_thread_id, *, target, binary):
        return copy

    async def invoke(request, _cancel, *, kind):
        launched.append(request)
        return "result"

    async def bind(request):
        return request

    async def end(request_id, result):
        ended.append((request_id, result))

    monkeypatch.setattr("core.fork_last_send.last_send", last_send)
    monkeypatch.setattr("core.fork_runtime.invoke_fork", invoke)
    monkeypatch.setattr("core.artifact_review_runtime.ARTIFACT_REVIEW_KIND",
                        replace(ARTIFACT_REVIEW_KIND, usage_binder=bind, end_handler=end))
    monkeypatch.setattr("llm.resolution.resolve_thread_target", lambda *_args, **_kwargs: TARGET)
    monkeypatch.setattr("core.fork_render.fork_binary", lambda *_args, **_kwargs: "claude")
    return launched, ended


async def _start_review(request_id: str, fork_id: str) -> None:
    """Start the review and wait for its pass to end."""
    from core.artifact_review_runtime import start
    from core.fork_runtime import handles

    await start(request_id)
    if fork_id in handles:
        await handles[fork_id].task


def _over_the_tail_cap(db, monkeypatch) -> None:
    """A finished turn whose history is longer than a cold start reads (the cap lowered to one row)."""
    monkeypatch.setattr("core.artifact_review_source.REVIEW_TAIL_MAX_ROWS", 1)
    _turn(db, "completed", "completed", messages=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("history", ["no_sealed_boundary", "history_tail_bound"])
async def test_a_review_with_no_cold_start_launches_from_the_reviewer_s_copy(
        review_env, monkeypatch, tmp_path, history):
    """Reading the reviewer's history for a cold start is no condition of a review pass: in its first turn, or
    with more history than a cold start reads, the pass still starts from the reviewer's last send."""
    db, artifact_id = review_env
    text_document(db, artifact_id, tmp_path)
    row = request(db, artifact_id)
    if history == "no_sealed_boundary":
        _turn(db, "running", "running", messages=True)
    else:
        _over_the_tail_cap(db, monkeypatch)
    copy = SimpleNamespace(name="copy")
    launched, ended = _copies(monkeypatch, copy)

    await _start_review(row["id"], row["fork_id"])

    (launch,) = launched
    assert launch.warm_source is copy and launch.cold_source is None
    assert ended == [(row["id"], "result")]


@pytest.mark.asyncio
@pytest.mark.parametrize("history", ["no_sealed_boundary", "history_tail_bound"])
async def test_a_review_with_no_copy_and_no_cold_start_fails_back_with_today_s_reason(
        review_env, monkeypatch, caplog, tmp_path, history):
    """With neither, the review fails back to its reviewer as it did before, under the reason it has no cold
    start; the case that left it with no copy is logged only."""
    db, artifact_id = review_env
    text_document(db, artifact_id, tmp_path)
    row = request(db, artifact_id)
    if history == "no_sealed_boundary":
        _turn(db, "running", "running", messages=True)
    else:
        _over_the_tail_cap(db, monkeypatch)
    launched, ended = _copies(monkeypatch, "tool_calls_outstanding")

    await _start_review(row["id"], row["fork_id"])

    assert launched == [] and ended == []
    fallback = stored(db, row["id"])
    assert fallback["node_id"] is not None and fallback["fork_id"] is None
    assert fallback["state"] == "failed" and fallback["reason"] == history
    assert "tool_calls_outstanding" in caplog.text


SMALL_WINDOW = replace(TARGET, context_window=32_768)


def _large_checkpoint(db, thread_id: str = "reviewer") -> None:
    """A finished turn and an installed checkpoint of it that by itself leaves a 32k window no input room."""
    from core.checkpoint_types import CheckpointRequest
    from infra.checkpoints import capture, create_running, install

    db.execute(
        "INSERT INTO active_turns(id,thread_id,execution_epoch,model,status,started_at,ended_at,boot_epoch) "
        "VALUES ('large-turn', ?, 0, 'claude-code/fixture-cc', 'completed', 't0', 't0', 'boot')", (thread_id,),
    )
    for role in ("user", "assistant"):
        insert_message(thread_id, role, f"large {role}", {"turn_id": "large-turn"}, msg_id=f"large-{role}", db=db)
    seq = db.execute("SELECT seq FROM messages WHERE id='large-assistant'").fetchone()[0]
    checkpoint = create_running(CheckpointRequest(
        id="checkpoint-large", thread_id=thread_id, history_epoch=0, previous_generation_id=None,
        through_seq=seq, through_message_id="large-assistant", trigger="manual", mode="warm",
        source_harness="claude-code", source_model="claude-code/fixture-cc", writer_harness="claude-code",
        writer_model="claude-code/fixture-cc", originating_turn_id=None, first_included_seq=1, started_at="t1",
    ), db=db)
    capture(checkpoint.id, raw_result="checkpoint line\n" * 20_000, usage_json=None, captured_at="t2", db=db)
    install(checkpoint.id, installed_at="t3", db=db)
    db.commit()


def _small_window(monkeypatch) -> None:
    monkeypatch.setattr("llm.resolution.resolve_thread_target", lambda *_args, **_kwargs: SMALL_WINDOW)


@pytest.mark.asyncio
async def test_a_checkpoint_too_large_for_a_cold_start_still_launches_from_the_copy(
        review_env, monkeypatch, tmp_path):
    """A saved checkpoint that leaves the window no room for a cold start is no reason to refuse a pass that
    starts from the reviewer's last send."""
    from core.artifact_review_source import CHECKPOINT_TOO_LARGE

    db, artifact_id = review_env
    text_document(db, artifact_id, tmp_path)
    row = request(db, artifact_id)
    _large_checkpoint(db)
    copy = SimpleNamespace(name="copy")
    launched, ended = _copies(monkeypatch, copy)
    _small_window(monkeypatch)

    _row, prepared, no_cold = _prepare(monkeypatch, row["id"], SMALL_WINDOW)
    assert prepared.cold_source is None and no_cold == CHECKPOINT_TOO_LARGE
    await _start_review(row["id"], row["fork_id"])

    (launch,) = launched
    assert launch.warm_source is copy and launch.cold_source is None
    assert ended == [(row["id"], "result")]


@pytest.mark.asyncio
async def test_a_checkpoint_too_large_with_no_copy_fails_back_with_today_s_reason(
        review_env, monkeypatch, tmp_path):
    db, artifact_id = review_env
    text_document(db, artifact_id, tmp_path)
    row = request(db, artifact_id)
    _large_checkpoint(db)
    launched, ended = _copies(monkeypatch, "tool_calls_outstanding")
    _small_window(monkeypatch)

    await _start_review(row["id"], row["fork_id"])

    assert launched == [] and ended == []
    fallback = stored(db, row["id"])
    assert fallback["state"] == "failed" and fallback["reason"] == "cold_request_build:ColdFoldInputTooLarge"


@pytest.mark.asyncio
async def test_an_instruction_too_large_on_its_own_still_refuses_even_with_a_copy(
        review_env, monkeypatch, tmp_path):
    """Only the checkpoint's share is forgiven: an instruction the window can't hold refuses the review
    before anything launches."""
    db, artifact_id = review_env
    text_document(db, artifact_id, tmp_path)
    row = request(db, artifact_id)
    _large_checkpoint(db)
    launched, ended = _copies(monkeypatch, SimpleNamespace(name="copy"))
    _small_window(monkeypatch)
    monkeypatch.setattr("core.artifact_review_runtime.instruction", lambda *_args: "instruction line\n" * 20_000)

    await _start_review(row["id"], row["fork_id"])

    assert launched == [] and ended == []
    fallback = stored(db, row["id"])
    assert fallback["state"] == "failed" and fallback["reason"] == "cold_request_build:ColdFoldInputTooLarge"
