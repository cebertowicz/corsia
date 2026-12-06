"""Retire a Claude Code handle whose exit deferred to a held transition fence."""

from __future__ import annotations

from typing import cast

from core.checkpoint_wait import CheckpointWaitScope
from subagents.cc_process_exit import _retire_idle_exit
from subagents.cc_runtime_helpers import _proc_is_alive
from subagents.cc_runtime_state import Broadcast, _LIVE


async def retire_exit_deferred_to_fence(
    child_thread_id: str, broadcast: Broadcast, db=None, *, finalize_callback,
) -> bool:
    """Retire the exited idle handle whose exit observer deferred to this fence.

    ``handle_process_exit`` never retires an idle handle through a held
    transition fence; the holder calls this before it releases the fence, so
    an exit observed during its transition (a refusal before the Turn became
    active, say) never leaves a dead handle bound. A handle Stop is closing
    stays Stop's.
    """
    live = _LIVE.get(child_thread_id)
    if live is None or live.session is None or _proc_is_alive(live.session):
        return False
    async with live.event_lock:
        if (
            _LIVE.get(child_thread_id) is not live
            or live.turn_active
            or live.pending_process_exit is not None
            or cast(CheckpointWaitScope, live.checkpoint_wait_scope).stop_requested
        ):
            return False
        return await _retire_idle_exit(
            child_thread_id, live, broadcast, db, finalize_callback, True,
        )
