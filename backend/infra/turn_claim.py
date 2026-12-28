"""Run a write that may claim a Turn without losing the claim to cancellation.

A write already in a DB worker commits even when its caller is cancelled, and
``run_in_db`` then raises the cancellation instead of returning the result. For a
write that claims a Turn, that result is the only thing that would drive it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import wraps
from typing import TypeVar

from infra.db_async import run_in_db
from infra.thread_input_types import ClaimedBatch, TurnAdmission

T = TypeVar("T")


async def run_claiming(
    write: Callable[..., T], /, *args, claim_of: Callable[[T], TurnAdmission | None], **kwargs,
) -> T:
    """Run ``write``; if its caller is cancelled after it commits, end what it claimed.

    The Turn ends as cancelled, as it does when the same caller is cancelled at
    any later step before a runtime owns it.
    """
    committed: list[T] = []

    @wraps(write)  # the DB pool names the job by its function
    def claiming(*call_args, **call_kwargs) -> T:
        result = write(*call_args, **call_kwargs)
        committed.append(result)
        return result

    try:
        return await run_in_db(claiming, *args, **kwargs)
    except asyncio.CancelledError as cancelled:
        claim = claim_of(committed[0]) if committed else None
        if isinstance(claim, ClaimedBatch):
            from infra.failed_child_admission import settle_failed_batch

            await settle_failed_batch(claim, cancelled)
        elif claim is not None:
            from infra.turn_admission_driver import drive_turn_admission

            await drive_turn_admission(claim)
        raise
