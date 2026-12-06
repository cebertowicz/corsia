"""Retire a Claude Code handle whose exit deferred to a held transition fence."""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from typing import TYPE_CHECKING, cast

from core.checkpoint_wait import CheckpointWaitScope
from subagents.cc_process_exit import _CommittedTerminalFailure, _retire_idle_exit
from subagents.cc_runtime_helpers import _proc_is_alive
from subagents.cc_runtime_state import Broadcast, _LIVE

if TYPE_CHECKING:
    from core.turn_core import TurnIdentity

log = logging.getLogger("subagents.cc_runtime")


async def retire_exit_deferred_to_fence(
    child_thread_id: str, broadcast: Broadcast, db=None, *, finalize_callback,
) -> bool:
    """Retire the exited idle handle whose exit observer deferred to this fence.

    ``handle_process_exit`` never retires an idle handle through a held
    transition fence; the holder calls this before it releases the fence, so
    an exit observed during its transition (a refusal before the Turn became
    active, say) never leaves a dead handle bound. It retires only an exit the
    observer has already deferred: one it has not yet seen is still its own, and
    a rejected native resume never reaches that deferral, so it stays bound for
    the next feed to rebuild. A handle Stop is closing stays Stop's.
    """
    live = _LIVE.get(child_thread_id)
    if (
        live is None or live.session is None or _proc_is_alive(live.session)
        or live.exit_deferred_session is not live.session
    ):
        return False
    async with live.event_lock:
        if (
            _LIVE.get(child_thread_id) is not live
            or live.exit_deferred_session is not live.session
            or live.turn_active
            or live.pending_process_exit is not None
            or cast(CheckpointWaitScope, live.checkpoint_wait_scope).stop_requested
        ):
            return False
        return await _retire_idle_exit(
            child_thread_id, live, broadcast, db, finalize_callback, True,
        )


async def accept_then_retire_deferred_exit(
    accept: Awaitable[TurnIdentity | None],
    child_thread_id: str, broadcast: Broadcast, db=None, *, finalize_callback,
) -> TurnIdentity | None:
    """Run ``accept`` under the held fence, then retire an exit it deferred.

    A retire failure never replaces a failure already leaving ``accept``: as
    in ``handle_process_exit``, a committed terminal must still reach its
    driver, so for one even a cancelled retire is logged, not raised.
    """
    try:
        identity = await accept
    except BaseException as failure:
        try:
            await retire_exit_deferred_to_fence(
                child_thread_id, broadcast, db, finalize_callback=finalize_callback,
            )
        except BaseException as error:
            if not isinstance(error, Exception) and not isinstance(failure, _CommittedTerminalFailure):
                raise
            log.error("cc_runtime: %s kept its exited process after a failed accept", child_thread_id, exc_info=error)
        raise
    await retire_exit_deferred_to_fence(
        child_thread_id, broadcast, db, finalize_callback=finalize_callback,
    )
    return identity
