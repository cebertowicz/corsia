"""What both delegate tools say and ask about the plan task they hand a worker.

``delegate_task`` and ``delegate_send`` hand over a plan task the same way: one
line in the worker's message names it, and a hand-over to a review step that a
check script settles names the version under review. Each of those is written
here once, so the two tools cannot describe or check it differently.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from dataclasses import replace
from functools import partial
from typing import Any

from infra.db_async import run_in_db
from infra.tool_result_errors import carry_failure

logger = logging.getLogger(__name__)

#: The ``version`` parameter of both tools.
VERSION_FIELD = {
    "type": ["string", "null"],
    "description": (
        "Optional: the commit or revision the review should read; a "
        "review step that settles with a check script refuses a hand-over without it."
    ),
}

#: Added to a failed start's error when the task could not be given back to the caller.
STILL_ATTACHED = (
    "Plan task {node_id} is still attached to worker {worker}, which did not start. To hand it to"
    " another worker, start one with delegate_task (plan_node_id='none'), then plan_update"
    " replace_spawned_thread on this task."
)


def with_task_line(message: str, step, parent_thread_id: str) -> str:
    """Add the line naming the handed plan task, or return ``message`` unchanged.

    The task is named by reference: its fields can be revised after dispatch,
    so the line points to a live read. What was asked is copied as of hand-over,
    the goal and done-when list of the whole piece of work: into ``step.task_line``
    for a helper, into the brief for a reviewer (``plans.asked``). The brief also
    states the step's check, so the reviewer judges against the step and not the
    author's framing; the task line follows the brief, outside the author's text,
    and the live read it names wins if the step changed. The task is in the
    parent's plan, so the worker reads it with the parent's ``thread_id`` (same
    user and project is the whole access rule), and that read does not depend on
    the attach, so a failed attach leaves the line true.
    """
    if step is None:
        return message
    return step.lead(message, step.task_line or (
        f'Your plan task: "{step.title}" ({step.node_id}). Read its intent and '
        f"acceptance criteria with plan_read(thread_id='{parent_thread_id}', "
        f"node_id='{step.node_id}') before you start, and again if you're told it changed."
    ))


def repeated(step, parent, text: str):
    """``text``, to a worker already on ``step``, as a message that says what was asked when it was written.

    None when it only names the task, as one written to a worker that was given it does.
    """
    from plans import public

    plain = replace(step, brief=None, task_line=None)
    if text.endswith(with_task_line("", plain, str(parent["id"])).strip()):
        return None
    return public.RepeatedMessage(step, parent, text)


def retried(worker: str, text: str):
    """The same for the copy a person's Retry sends, or None when it hands over no task ``worker`` has now."""
    from plans import public

    held = public.step_in_hand(worker)
    if held is None:
        return None
    step, sender = held
    return repeated(step, {"id": sender}, text) if public.handed_read_call(sender, step.node_id) in text else None


async def version_refusal(step, version) -> str | None:
    """The error for handing ``step`` over without the version its check script needs, or None.

    Asked before anything is spawned or sent, so a refused call leaves no worker
    behind. A send to the worker already on the task starts no review and is not
    refused, unless it hands a review over again after its script gave no result.
    """
    from plans import public

    if step is None or step.already_attached:
        return None
    refused = await run_in_db(partial(public.review_version_refusal, step.node_id, version))
    return None if refused is None else f"Error: {refused}"


async def handing_over(first, start: Awaitable[dict[str, Any] | str]) -> dict[str, Any] | str:
    """Await a new worker's ``start``; if it fails after the worker took the task, the caller has the task back.

    Where giving it back fails too, the error says the task is still with that worker.
    """
    try:
        started = await start
    except GeneratorExit:  # discarded, so no await can finish
        raise
    except BaseException:
        await _take_back(first)
        raise
    if isinstance(started, str):
        if await _take_back(first):
            return started
        stuck = STILL_ATTACHED.format(node_id=first.step.node_id, worker=first.worker)
        return carry_failure(started, f"{started}\n\n{stuck}")
    _log_refused(first)
    await _announce(first)
    return started


async def sending(later, send: Awaitable[dict[str, Any] | str]) -> dict[str, Any] | str:
    """Await the ``send`` of a message to a worker the caller has; a refused hand-over is its error."""
    try:
        sent = await send
    except GeneratorExit:  # discarded, so no await can finish
        raise
    except BaseException as error:
        await _announce(later)
        if later is None or error is not later.error:
            raise
        _log_refused(later)
        return f"Error: invalid request, fix and resend - {error}"
    await _announce(later)
    return sent


async def _announce(handed) -> None:
    """Tell the app and drive whoever a committed hand-over woke. The write stands, so a failure is only logged."""
    from plans import public

    if handed is None or handed.deferred is None:
        return
    try:
        public.deliver_deferred(handed.deferred)
        await public.drive_deferred(handed.deferred)
    except Exception:
        logger.exception("%s hand-over wake failed for plan task %s", handed.via, handed.step.node_id)


async def _take_back(first) -> bool:
    """Give the task back to the caller, if the worker had it. False when it is still with the worker."""
    from plans import public

    if first is None or first.worker is None:
        return True
    try:
        first.deferred = await run_in_db(partial(public.take_back_delegated_step, first))
    except Exception:
        logger.exception("plan task %s stayed with worker %s, which did not start", first.step.node_id, first.worker)
        return False
    await _announce(first)
    return True


def _log_refused(handed) -> None:
    """Log a refusal that is a defect, not an answer to the caller."""
    from plans import public

    if handed is None or handed.error is None or isinstance(handed.error, (public.PlanError, PermissionError)):
        return
    logger.error("%s hand-over of plan task %s failed", handed.via, handed.step.node_id, exc_info=handed.error)
