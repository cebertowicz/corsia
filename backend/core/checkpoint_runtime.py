"""One linear checkpoint execution and its exact cancellation handles."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

from core.checkpoint_capture import commit_end, failure_text, read_checkpoint as _read
from core.checkpoint_cold_fallback import invoke_with_cold_correction
from core.checkpoint_fold_gate import refuse_limited_target as _refuse_limited_target
from core.checkpoint_fork_kind import CHECKPOINT_KIND
from core.fork_types import (
    ForkNotAdmitted,
    ProviderForkRequest,
    ProviderForkResult,
)
from core.checkpoint_types import (
    CheckpointRecord,
    CheckpointRequest,
    CheckpointTargetLimited,
    IdleCheckpointAdmissionResult,
    IdleCheckpointDisposition,
    IdleCheckpointReason,
)
from infra import checkpoint_queries
from infra import checkpoints as checkpoint_store
from infra import checkpoint_receipts
from infra import idle_checkpoints as idle_checkpoint_store
from infra.app_loop import shutting_down
from infra.checkpoints import CheckpointConflict
from infra.db_async import run_in_db
from infra.time import utc_now_iso


from core.fork_runtime import ForkHandle, forget, handles as _tasks

_T = TypeVar("_T")
_wakes: set[asyncio.Task[None]] = set()
# Attempts whose row is being committed, by checkpoint id: the row can be read
# before its task is in ``_tasks``. Set once the task is there or never will be.
_starting: dict[str, asyncio.Event] = {}


async def _invoke(
    request: ProviderForkRequest,
    cancel_event: asyncio.Event,
) -> ProviderForkResult:
    if request.cold_source is not None:
        from infra.continuity_staging import frozen_continuity_index

        index = await run_in_db(
            frozen_continuity_index, request.fork_id, request.thread_id,
        )
        # The index goes first so the instruction is the last text the writer reads.
        request = replace(
            request,
            instruction=(
                "[CORSIA frozen continuity index]\n"
                + index
                + "\n\n"
                + request.instruction
            ),
        )
    from core.placement_review import attach_review

    request = await attach_review(request)
    request = await CHECKPOINT_KIND.usage_binder(request)
    from core.fork_runtime import invoke_fork

    async def record_input(first_included_seq: int | None) -> None:
        await run_in_db(
            checkpoint_store.admit_cold_input, request.fork_id,
            first_included_seq=first_included_seq,
        )

    async def bind_executor(executor):
        handle = _tasks.get(request.fork_id)
        if handle is None or handle.thread_id != request.thread_id:
            raise ForkNotAdmitted("fork invocation no longer owns its tools")
        handle.tool_executor = executor

    return await invoke_fork(
        request, cancel_event, kind=CHECKPOINT_KIND,
        on_cold_input=record_input, on_tool_executor=bind_executor,
    )


def _broadcast_changed(thread_id: str) -> None:
    from infra import state
    from loguru import logger

    try:
        state.broadcast_to_thread(
            thread_id,
            {"type": "checkpoint_changed", "thread_id": thread_id},
        )
    except Exception:
        logger.exception("checkpoint invalidation broadcast failed: {}", thread_id)


async def _notify_completion(record: CheckpointRecord) -> None:
    """Invalidate the durable projection and re-drive the ordinary FIFO."""
    _broadcast_changed(record.thread_id)
    from infra.thread_execution import drive_thread
    from loguru import logger

    if record.status == "installed":
        from infra.send_broadcast import broadcast_message_rows

        try:
            await broadcast_message_rows(
                record.thread_id,
                (checkpoint_receipts.completion_receipt_id(record.id),),
            )
        except Exception:
            logger.exception(
                "checkpoint completion receipt broadcast failed: {}", record.id,
            )
        from core import checkpoint_sizes, placement_worker

        checkpoint_sizes.start_save(record.id)
        placement_worker.poke()

    # A failed wake belongs to its thread: the input stays in the durable FIFO
    # for the next drive, and service health is unaffected.
    async def redrive() -> None:
        try:
            await drive_thread(record.thread_id)
        except Exception:
            logger.exception(
                "checkpoint completion wake failed: {}", record.thread_id,
            )

    wake = asyncio.create_task(
        redrive(), name=f"checkpoint-wake:{record.thread_id}",
    )
    _wakes.add(wake)
    wake.add_done_callback(_wakes.discard)


async def _execute(
    checkpoint_id: str,
    provider_request: ProviderForkRequest,
    cancel_event: asyncio.Event,
) -> CheckpointRecord:
    # This task owns the attempt and ends its row terminal before it exits: a
    # refused end write is repeated until it commits. Only process shutdown
    # leaves a row for reconcile_startup_checkpoints.
    try:
        if cancel_event.is_set():
            raise asyncio.CancelledError
        if provider_request.target.harness in {'claude-code', 'codex'}:
            from core.fork_account import admit_fork

            provider_request = await run_in_db(admit_fork, provider_request)
            if cancel_event.is_set():
                raise asyncio.CancelledError
        result = await invoke_with_cold_correction(
            provider_request, cancel_event, _invoke,
        )
        if cancel_event.is_set():
            raise asyncio.CancelledError
        try:
            return await CHECKPOINT_KIND.end_handler(checkpoint_id, result)
        except Exception:
            from loguru import logger

            logger.exception("checkpoint capture or install raised: {}", checkpoint_id)
            raise
    except asyncio.CancelledError:
        ended_at = utc_now_iso()
        await commit_end(
            checkpoint_id, lambda: checkpoint_store.cancel(checkpoint_id, ended_at=ended_at),
        )
        return await _read(checkpoint_id)
    except Exception as error:
        return await CHECKPOINT_KIND.limit_or_failure_handler(checkpoint_id, error)
    finally:
        record = await _read(checkpoint_id)
        await _notify_completion(record)


def _validate_pair(
    request: CheckpointRequest,
    provider_request: ProviderForkRequest,
) -> None:
    if (
        provider_request.fork_id != request.id
        or provider_request.thread_id != request.thread_id
    ):
        raise ValueError("checkpoint row and provider request identity differ")
    if provider_request.target.harness != request.writer_harness:
        raise ValueError("checkpoint writer harness differs from provider target")
    if provider_request.target.catalog_id != request.writer_model:
        raise ValueError("checkpoint writer model differs from provider target")


def _launch_checkpoint(
    request: CheckpointRequest,
    provider_request: ProviderForkRequest,
) -> None:
    cancel_event = asyncio.Event()
    task = asyncio.create_task(
        _execute(request.id, provider_request, cancel_event),
        name=f"checkpoint:{request.id}",
    )
    _tasks[request.id] = ForkHandle(
        task, cancel_event, request.thread_id, kind=CHECKPOINT_KIND, request=provider_request,
    )
    task.add_done_callback(lambda done: forget(request.id, done))
    _broadcast_changed(request.thread_id)


async def _start_attempt(
    request: CheckpointRequest,
    provider_request: ProviderForkRequest,
    admitted: Callable[[_T], bool],
    operation: Callable[..., _T],
    *args: Any,
) -> tuple[_T, asyncio.CancelledError | None]:
    """Commit an attempt's row and register the task that ends it.

    A requester cancelled during the commit still launches the task and gets
    its cancellation back, so the row is never left without its task. Once
    shutdown begins no task is started: it might miss the join of live
    attempts, and reconcile_startup_checkpoints ends the row.
    """
    started = _starting[request.id] = asyncio.Event()
    try:
        result, cancelled = await _finish_commit(run_in_db(operation, *args))
        if admitted(result) and not shutting_down():
            _launch_checkpoint(request, provider_request)
        return result, cancelled
    finally:
        _starting.pop(request.id, None)
        started.set()


async def _finish_commit(
    work: Coroutine[Any, Any, _T],
) -> tuple[_T, asyncio.CancelledError | None]:
    """Finish ``work`` even if its requester is cancelled; return that cancellation."""
    commit = asyncio.create_task(work)
    cancelled: asyncio.CancelledError | None = None
    while not commit.done():
        try:
            await asyncio.shield(commit)
        except asyncio.CancelledError as error:
            cancelled = error
        except Exception:
            break
    if cancelled is not None and not commit.cancelled() and (failure := commit.exception()):
        raise cancelled from failure
    return commit.result(), cancelled


async def request_checkpoint(
    request: CheckpointRequest,
    provider_request: ProviderForkRequest | None,
    *,
    owned: bool = False,
) -> CheckpointRecord:
    """Coalesce or start one already-admitted provider invocation.

    An ``owned`` attempt is part of the requesting Turn's work: if the Turn is
    cancelled during the row's commit, the attempt ends before the Turn does,
    with no provider call. Any other attempt outlives its requester.
    """
    active = await run_in_db(checkpoint_queries.active_for_thread, request.thread_id)
    if active is not None:
        return active
    if provider_request is None:
        raise ForkNotAdmitted("checkpoint provider capacity is unavailable")
    _validate_pair(request, provider_request)
    await _refuse_limited_target(provider_request)
    try:
        record, cancelled = await _start_attempt(
            request, provider_request, lambda created: created.id == request.id,
            checkpoint_store.create_running, request,
        )
    except CheckpointConflict:
        active = await run_in_db(checkpoint_queries.active_for_thread, request.thread_id)
        if active is not None:
            return active
        raise
    if cancelled is not None:
        # Nothing awaits between the launch and this signal, so the attempt
        # reads it at its first step.
        if owned and (handle := _tasks.get(request.id)) is not None:
            handle.cancel_event.set()
            await asyncio.wait((handle.task,))
        raise cancelled
    return record


async def request_idle_checkpoint(turn_id: str, admission):
    """Atomically consume one due marker and start only its admitted warm call."""
    request = None if admission is None else admission.request
    provider_request = None if admission is None else admission.provider_request
    if request is not None:
        if provider_request is None:
            raise ForkNotAdmitted("idle checkpoint has no warm provider request")
        _validate_pair(request, provider_request)
    target_limited = False
    if request is not None and provider_request is not None:
        # Read outside the shield below so a cancelled fire is not held by the gate.
        try:
            await _refuse_limited_target(provider_request)
        except CheckpointTargetLimited:
            target_limited = True
            request = provider_request = None
    consume = idle_checkpoint_store.consume_idle_marker
    if request is None or provider_request is None:
        result, cancelled = await _finish_commit(run_in_db(consume, turn_id, None))
    else:
        result, cancelled = await _start_attempt(
            request, provider_request,
            lambda idle: idle.disposition is IdleCheckpointDisposition.ADMITTED
            and idle.record is not None,
            consume, turn_id, request,
        )
    if target_limited and result.disposition is IdleCheckpointDisposition.REFUSED:
        result = replace(result, reason=IdleCheckpointReason.TARGET_LIMITED)
    if cancelled is not None:
        raise cancelled
    return result


async def fail_idle_checkpoint(
    turn_id: str,
    request: CheckpointRequest | None,
    error: BaseException,
) -> IdleCheckpointAdmissionResult:
    """Atomically consume an idle marker as a typed failed attempt."""
    result, cancelled = await _finish_commit(run_in_db(
        idle_checkpoint_store.consume_idle_marker_failure,
        turn_id,
        request,
        error=failure_text(error),
        ended_at=utc_now_iso(),
    ))
    if (
        result.disposition is IdleCheckpointDisposition.FAILED
        and result.record is not None
    ):
        _broadcast_changed(result.record.thread_id)
    if cancelled is not None:
        raise cancelled
    return result


async def _live_handle(checkpoint_id: str) -> ForkHandle | None:
    """The attempt's handle, once any commit of its row in progress has registered it."""
    started = _starting.get(checkpoint_id)
    if started is not None:
        await started.wait()
    return _tasks.get(checkpoint_id)


async def await_checkpoint(checkpoint_id: str) -> CheckpointRecord:
    """Await live work without transferring cancellation ownership."""
    handle = await _live_handle(checkpoint_id)
    if handle is not None:
        return await asyncio.shield(handle.task)
    return await _read(checkpoint_id)


async def cancel_checkpoint(checkpoint_id: str) -> CheckpointRecord:
    """Signal only the exact live call and return its durable cancellation."""
    handle = await _live_handle(checkpoint_id)
    if handle is not None:
        handle.cancel_event.set()
    cancelled = await run_in_db(
        checkpoint_store.cancel,
        checkpoint_id,
        ended_at=utc_now_iso(),
    )
    record = cancelled or await _read(checkpoint_id)
    if cancelled is not None:
        _broadcast_changed(record.thread_id)
    return record


async def shutdown_checkpoint_wakes() -> None:
    """Cancel checkpoint-only completion wakes after shared forks are joined."""
    wakes = tuple(_wakes)
    for wake in wakes:
        wake.cancel()
    await asyncio.gather(*wakes, return_exceptions=True)


async def reconcile_startup_checkpoints() -> tuple[CheckpointRecord, ...]:
    """Resolve the only two nonterminal crash windows once at startup."""
    records = await run_in_db(
        checkpoint_store.reconcile_startup,
        reconciled_at=utc_now_iso(),
    )
    for record in records:
        await _notify_completion(record)
    return records
