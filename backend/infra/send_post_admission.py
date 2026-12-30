"""Post-commit handling for a send whose input is already durably admitted."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable
from typing import Callable

from infra.db_async import run_in_db
from infra.send_types import InboxQueuedInput, InputReceipt, SendRejected, StoppedBeforeWrite
from infra.thread_input_types import ClaimedBatch, HeldAdmission
from infra.thread_driver import InputAdmission
from llm.resolution import ExecutionTarget

log = logging.getLogger("infra.send_service")


async def target_for(
    admission: InputAdmission, supplied: ExecutionTarget | None,
) -> ExecutionTarget:
    from infra.send_target import resolve_target, scope_supplied_target

    model = admission.accepted.target_model
    thread_id = admission.accepted.thread_id
    if supplied is not None and supplied.catalog_id == model:
        # A caller's own resolution may predate the thread's policy: scope it here too.
        return await scope_supplied_target(supplied, thread_id=thread_id)
    return await resolve_target(model, thread_id=thread_id)


async def publish_projection(step: str, admission: InputAdmission, call: Callable) -> None:
    """Run one display projection or timing wake; it never moves delivery.

    The input is durable and its delivery state is owned elsewhere, so a
    failure here is logged with its traceback and never fails the send.
    """
    try:
        result = call()
        if inspect.isawaitable(result):
            await result
    except Exception:
        log.exception(
            "post-admission %s failed for input %s",
            step, admission.accepted.message_id[:8],
        )


async def publish_accepted_admission(
    admission: InputAdmission, text: str, metadata: dict | None, *, role: str,
    broadcast_input: bool, broadcast_exclude_ws: object,
    delivery_after_failed_prefix: str | None, on_admitted: Callable | None,
) -> InboxQueuedInput:
    """Publish the durable input and its receipt before any delivery or control I/O."""
    from functools import partial
    from infra.send_service import broadcast_accepted_input

    accepted = admission.accepted
    held = accepted.delivery_error is not None
    await broadcast_passive(admission, broadcast_input)
    if broadcast_input and not accepted.duplicate and delivery_after_failed_prefix in (None, "queued"):
        await publish_projection(
            "input broadcast", admission,
            partial(broadcast_accepted_input, admission, text, metadata, role=role,
                    exclude_ws=None if held else broadcast_exclude_ws),
        )
    queued = InboxQueuedInput(
        InputReceipt(accepted.thread_id, accepted.message_id, accepted.input_order,
                     accepted.revision, accepted.created_at),
        held=admission.batch if isinstance(admission.batch, HeldAdmission) else None,
        admission_hold=accepted.delivery_error if held else None,
        duplicate=accepted.duplicate, delivery_state=accepted.delivery_state,
    )
    if on_admitted is not None:
        await publish_projection("on_admitted", admission, partial(on_admitted, queued))
    return queued


async def request_boundary_for_admission(
    admission: InputAdmission, supplied: ExecutionTarget | None,
) -> None:
    """Wake the active harness for an apply-now input at its safe boundary."""
    from infra import send_service

    target = await target_for(admission, supplied)
    await send_service.request_safe_boundary(admission.accepted.thread_id, target.harness)


async def raise_if_undelivered(admission: InputAdmission) -> str:
    """Raise the sender's answer if this input itself ended undelivered, whoever drove it; else return its state.

    One taken back while queued also ends cancelled, but no Stop ended it: the caller answers for that.
    """
    from infra.input_admission import input_delivery, stopped_with_its_turn

    message_id = admission.accepted.message_id
    state, error = await run_in_db(input_delivery, message_id)
    if state == "failed":
        raise SendRejected(
            409,
            error or "The accepted input did not reach a Turn.",
            metadata={"cause": "input_delivery_failed", "message_ids": (message_id,)},
            input_undeliverable=True,
        )
    if state == "cancelled" and await run_in_db(stopped_with_its_turn, message_id):
        raise StoppedBeforeWrite
    return state


async def fail_unrun_claim(admission: InputAdmission, error: BaseException) -> None:
    """Settle the claimed Turn no executor will run, then raise the sender's answer.

    Turn settlement is the owner that fails the input visibly with a reason
    (as ``drive_claimed_batch`` relies on). The sender then gets the same
    ``input_undeliverable`` answer a same-key retry gets. Always raises; a
    settlement failure propagates chained to the original error.
    """
    from core.turn_core import settle_turn_terminal, terminal_error_detail
    from infra.input_admission import input_delivery

    message_id = admission.accepted.message_id
    cancelled = isinstance(error, asyncio.CancelledError)
    try:
        await settle_turn_terminal(
            admission.batch.turn_id,  # type: ignore[union-attr]
            "cancelled" if cancelled else "error",
            terminal_error_detail(error) or None,
        )
    except Exception as settle_error:
        raise settle_error from error
    if not isinstance(error, Exception):
        raise error
    state, reason = await run_in_db(input_delivery, message_id)
    if state not in {"failed", "cancelled"}:
        raise error
    raise SendRejected(
        409,
        reason or "The accepted input failed delivery.",
        metadata={"cause": "input_delivery_failed", "message_ids": (message_id,)},
        input_undeliverable=True,
    ) from error


async def drive_earlier_inputs(batch: ClaimedBatch, sent_id: str) -> bool:
    """Run a send's claimed Turn when it holds only inputs queued before the sent one; False when it is the send's own.

    A pending model switch or a held input can end the claim before the sent input. The Turn runs on
    the model its own inputs were queued for, and settles its own failure: that is logged here and
    never raised, because it is not the answer to this send.
    """
    if any(item.message_id == sent_id for item in batch.items):
        return False
    from infra.turn_admission_driver import drive_turn_admission

    try:
        await drive_turn_admission(batch)
    except Exception:
        log.exception("the Turn of the inputs queued before input %s failed", sent_id[:8])
    return True


async def resolve_claimed_target(
    admission: InputAdmission,
    resolve: Callable[[], Awaitable[ExecutionTarget]],
) -> ExecutionTarget | InboxQueuedInput:
    """Resolve the claimed Turn's target, or settle the Turn no executor will run.

    An unrunnable target holds the FIFO head for recovery. Any failure before
    an executor owns the Turn, the hold's own included, settles it exactly as
    ``drive_claimed_batch`` does and raises the sender's answer.
    """
    from infra.unavailable_model_recovery import hold_unless_runnable

    try:
        return await hold_unless_runnable(
            await resolve(), admission.batch, sent_id=admission.accepted.message_id)
    except GeneratorExit:  # discarded, so no await can finish: startup recovery ends the Turn
        raise
    except BaseException as error:
        await fail_unrun_claim(admission, error)
        raise


async def broadcast_passive(admission: InputAdmission, broadcast_input: bool) -> None:
    """Publish the passive context row that rode in with this admission."""
    if broadcast_input and admission.passive is not None:
        from infra.send_broadcast import broadcast_message_rows

        await publish_projection(
            "passive broadcast", admission,
            lambda: broadcast_message_rows(
                admission.accepted.thread_id, (admission.passive.message_id,),
            ),
        )
