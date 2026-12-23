"""Codex live fence: fencing, quiescing and exactly terminating one live app-server turn."""

from __future__ import annotations

import logging
import asyncio
from collections.abc import Awaitable, Callable

from core.turn_core import TurnIdentity
from subagents.codex_runtime_terminal import (
    finish_interrupted_if_still_owned as _finish_interrupted_if_still_owned,
)
from subagents.codex_runtime_state import (
    _APP_SESSIONS, _LIVE, _PROVIDER_CONTEXT_UNTRUSTED, _LiveCodex, finalize_live,
)
from subagents.codex_runtime_support import async_method as _async_method
from subagents.codex_turn_settlement import _DYNAMIC_TOOL_DRAIN_TIMEOUT_S, _finish_transport_exit

log = logging.getLogger(__name__)


async def _await_dynamic_fence(
    thread_id: str,
    label: str,
    awaitable: Awaitable[object],
    *,
    deadline: float,
    restore: Callable[[], None],
) -> tuple[bool, object | None]:
    """Await one bounded fence stage and restore a surviving exact session."""
    timeout = max(0.0, deadline - asyncio.get_running_loop().time())
    try:
        return True, await asyncio.wait_for(awaitable, timeout=timeout)
    except asyncio.CancelledError:
        restore()
        raise
    except Exception as exc:  # noqa: BLE001 — every failed stage retains owner
        log.error(
            "codex_runtime: %s %s fence failed: %s",
            thread_id,
            label,
            exc,
        )
        restore()
        return False, None


def _restore_dynamic_admission(
    thread_id: str,
    live: _LiveCodex,
    session,
    restore,
) -> None:
    owner = _LIVE.get(thread_id)
    if (
        _APP_SESSIONS.get(thread_id) is session
        and (owner is None or owner is live)
        and getattr(session, "returncode", None) is None
        and not live.provider_context_untrusted
        and thread_id not in _PROVIDER_CONTEXT_UNTRUSTED
    ):
        restore()


def _has_exact_live_owner(thread_id: str, live: _LiveCodex, stage: str) -> bool:
    owner = _LIVE.get(thread_id)
    if owner is None or owner is live:
        return True
    log.error(
        "codex_runtime: %s live owner changed at %s fence",
        thread_id,
        stage,
    )
    return False


async def _terminate_turn_foreground_process(
    thread_id: str,
    live: _LiveCodex,
    restore=None,
) -> bool:
    identity = live.corsia_turn
    if not isinstance(identity, TurnIdentity) or not _has_exact_live_owner(
        thread_id,
        live,
        "process cleanup",
    ):
        log.error(
            "codex_runtime: %s dynamic-tool live has no exact process identity",
            thread_id,
        )
        return False
    from host_access.processes import PROCESS_OWNER

    try:
        await PROCESS_OWNER.terminate_turn(
            thread_id,
            identity.turn_id,
            foreground_only=True,
            reason="codex_turn_interrupted",
        )
    except asyncio.CancelledError:
        if restore is not None:
            restore()
        raise
    except Exception as exc:
        log.error(
            "codex_runtime: %s foreground process cleanup failed: %s",
            thread_id,
            exc,
        )
        return False
    return _has_exact_live_owner(thread_id, live, "process cleanup")


async def _finish_dead_app_server_fence(
    thread_id: str,
    live: _LiveCodex,
    session,
    returncode: int,
    bcast,
    *,
    deadline: float,
    restore,
) -> bool:
    wait_reader_drained = _async_method(session, "wait_reader_drained")
    if wait_reader_drained is None:
        log.error(
            "codex_runtime: dead app-session has no reader-drained fence for %s",
            thread_id,
        )
        return False
    ok, _ = await _await_dynamic_fence(
        thread_id,
        "stdout reader",
        wait_reader_drained(),
        deadline=deadline,
        restore=restore,
    )
    if not ok or not _has_exact_live_owner(thread_id, live, "reader"):
        return False
    if _LIVE.get(thread_id) is None:
        return True
    if _APP_SESSIONS.get(thread_id) is not session:
        log.error(
            "codex_runtime: %s app-session owner changed at reader fence",
            thread_id,
        )
        return False
    try:
        await _finish_transport_exit(
            thread_id,
            live,
            session,
            returncode,
            "",
            bcast,
        )
        return True
    except Exception as exc:
        log.error(
            "codex_runtime: dead app-session recovery failed for %s: %s",
            thread_id,
            exc,
        )
        return False


async def _finish_live_app_server_fence(
    thread_id: str,
    live: _LiveCodex,
    interrupt,
    *,
    deadline: float,
    restore,
) -> bool:
    ok, _ = await _await_dynamic_fence(
        thread_id,
        "durable tool-result",
        live.tools_settled.wait(),
        deadline=deadline,
        restore=restore,
    )
    if not ok:
        return False
    if live.tool_step_ids:
        log.error("codex_runtime: %s durable tool rows remain", thread_id)
        restore()
        return False
    if _LIVE.get(thread_id) is None:
        return True
    if not _has_exact_live_owner(thread_id, live, "pre-terminal"):
        return False
    remaining = max(0.0, deadline - asyncio.get_running_loop().time())
    ok, confirmed = await _await_dynamic_fence(
        thread_id,
        "provider terminal",
        interrupt(timeout=remaining),
        deadline=deadline,
        restore=restore,
    )
    if not ok or confirmed is not True:
        if ok:
            restore()
        return False
    if not _has_exact_live_owner(thread_id, live, "terminal"):
        return False
    if live.tool_step_ids or not live.tools_settled.is_set():
        log.error(
            "codex_runtime: %s tool ownership reappeared at terminal fence",
            thread_id,
        )
        restore()
        return False
    return True


async def _quiesce_app_server_tool_turn(
    thread_id: str,
    live: "_LiveCodex",
    bcast,
) -> bool | None:
    """Fence admitted request, durable result, then provider terminal."""
    from functools import partial

    session = live.session
    revoke = getattr(session, "revoke_dynamic_tool_admission", None)
    restore_admission = getattr(session, "restore_dynamic_tool_admission", None)
    wait_idle = _async_method(session, "wait_dynamic_tool_requests_idle")
    interrupt = _async_method(session, "interrupt")
    if not callable(revoke) or not callable(restore_admission) or wait_idle is None:
        return None
    restore = partial(
        _restore_dynamic_admission,
        thread_id,
        live,
        session,
        restore_admission,
    )
    revoke()
    if interrupt is None:
        log.error(
            "codex_runtime: %s dynamic-tool live has no interrupt fence",
            thread_id,
        )
        restore()
        return False
    if not await _terminate_turn_foreground_process(thread_id, live, restore):
        return False

    deadline = asyncio.get_running_loop().time() + _DYNAMIC_TOOL_DRAIN_TIMEOUT_S
    ok, _ = await _await_dynamic_fence(
        thread_id,
        "dynamic request",
        wait_idle(),
        deadline=deadline,
        restore=restore,
    )
    if not ok or not _has_exact_live_owner(thread_id, live, "request"):
        return False

    returncode = getattr(session, "returncode", None)
    if returncode is not None:
        return await _finish_dead_app_server_fence(
            thread_id,
            live,
            session,
            returncode,
            bcast,
            deadline=deadline,
            restore=restore,
        )
    return await _finish_live_app_server_fence(
        thread_id,
        live,
        interrupt,
        deadline=deadline,
        restore=restore,
    )


async def _quiesce_tool_turn(
    thread_id: str,
    live: "_LiveCodex",
    bcast,
    *,
    db=None,
) -> bool | None:
    """Quiesce one managed app-server turn at its dynamic-tool boundary."""
    return await _quiesce_app_server_tool_turn(thread_id, live, bcast)


async def _fence_exact_live(thread_id: str, live: "_LiveCodex") -> bool:
    """Stop the exact provider process while its handle owns the Turn."""
    live.provider_context_untrusted = True
    terminate = _async_method(live.session, "terminate")
    if terminate is None:
        log.error(
            "codex_runtime: drained live %s has no terminate method",
            thread_id,
        )
        return False
    try:
        await terminate()
    except Exception as exc:  # noqa: BLE001 — unproven death retains evidence
        log.error(
            "codex_runtime: terminate failed for drained live %s: %s",
            thread_id,
            exc,
        )
        return False
    current = _LIVE.get(thread_id)
    if current is not None and current is not live:
        log.error(
            "codex_runtime: %s live owner changed during exact termination",
            thread_id,
        )
        return False
    return True


def _release_exact_live(thread_id: str, live: "_LiveCodex") -> None:
    """Release only the exact local handle after its Turn is terminal."""
    current = _LIVE.get(thread_id)
    finalize_live(thread_id, live)
    if current is not None and current is not live:
        return
    if _APP_SESSIONS.get(thread_id) is live.session:
        _APP_SESSIONS.pop(thread_id, None)


async def _terminate_exact_live(thread_id: str, live: "_LiveCodex") -> bool:
    """Terminate and remove only the exact live proven terminal and drained."""
    if not await _fence_exact_live(thread_id, live):
        return False
    _release_exact_live(thread_id, live)
    return True


async def _finish_fenced_live(
    thread_id: str,
    live: _LiveCodex,
    cause: str,
    bcast,
    *,
    db=None,
) -> bool:
    if not await _finish_interrupted_if_still_owned(
        thread_id,
        live,
        cause,
        bcast,
        db=db,
    ):
        return False
    return await _terminate_exact_live(thread_id, live)
