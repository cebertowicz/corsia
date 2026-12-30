"""What both delegate tools say and ask about the plan task they hand a worker.

``delegate_task`` and ``delegate_send`` hand over a plan task the same way: one
line in the worker's message names it, and a hand-over to a review step that a
check script settles names the version under review. Each of those is written
here once, so the two tools cannot describe or check it differently.
"""

from __future__ import annotations

from functools import partial

from infra.db_async import run_in_db

#: The ``version`` parameter of both tools.
VERSION_FIELD = {
    "type": ["string", "null"],
    "description": (
        "Optional: the commit or revision the review should read; a "
        "review step that settles with a check script refuses a hand-over without it."
    ),
}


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
