"""Replace a running managed oMLX under the recovery owner: for a new build, or to get its cache back."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from llm.providers import omlx_restart as restart
from llm.providers.omlx_settings import require_key


async def recorded_version(server_id: str) -> str | None:
    """Read the running build from the supervisor's authoritative spawn record."""
    from infra.config import RUNTIME_DIR
    from infra.db_async import run_in_db
    from llm.providers.omlx_process import recorded_omlx_version

    return await run_in_db(recorded_omlx_version, RUNTIME_DIR, server_id)


def schedule_upgrade(
    server_id: str, life: restart.Life | None, recorded: str | None, wanted: str,
    stop: Callable[[dict], Awaitable[dict[str, Any]]], start: Callable[[dict], Awaitable[dict[str, Any]]],
    tail_log: Callable[[str], str], timeout: float,
) -> asyncio.Task | None:
    """Close admission and capture the observation before yielding."""
    from llm.network_discovery import get_loaded_model_ids

    if life is None or life.stopping or recorded == wanted:
        return None
    if life.restart is not None:
        return life.restart
    loaded = sorted(get_loaded_model_ids(server_id))
    generation = life.exit_generation
    restart.prune_restart_window(life)

    prepare = partial(_prepare, server_id, life, recorded, wanted, stop, timeout)
    return restart.schedule(
        server_id, life,
        restart.recover(server_id, life, "upgrade", loaded, generation, start, tail_log,
                        timeout=timeout, prepare=prepare, version=wanted),
        hold_requests=True,
    )


def schedule_cache_restart(
    server_id: str, life: restart.Life | None,
    stop: Callable[[dict], Awaitable[dict[str, Any]]], start: Callable[[dict], Awaitable[dict[str, Any]]],
    tail_log: Callable[[str], str], timeout: float, *, again: bool = False,
) -> asyncio.Task | None:
    """Restart a server that lost its disk cache; one CORSIA doesn't run, or is stopping or replacing, is left alone.

    ``again`` asks only for a process whose loss was found earlier and that was left running then. Its
    caller has read the server idle for ``IDLE_GAP_SECONDS``.
    """
    from llm.network_discovery import get_loaded_model_ids

    if life is None or life.stopping or life.restart is not None or (again and not life.cache_lost):
        return None
    restart.prune_restart_window(life)
    prepare = partial(_prepare_cache_restart, server_id, life, stop, timeout, 1 if again else 2)
    return restart.schedule(
        server_id, life,
        restart.recover(server_id, life, "cache_lost", sorted(get_loaded_model_ids(server_id)), life.exit_generation,
                        start, tail_log, timeout=timeout, prepare=prepare),
        hold_requests=True, cache_restart=True,
    )


async def _prepare_cache_restart(
    server_id: str, life: restart.Life, stop: Callable[[dict], Awaitable[dict[str, Any]]], timeout: float,
    reads: int, context: restart.Recovery,
) -> dict[str, Any] | None:
    """Stop the server once idle. One that was left alone still answers, so held calls go on to it."""
    from llm.providers.omlx_lifecycle import read_models_status

    async def in_use() -> str | None:
        """A load has no request to wait for, and a model still loading isn't listed to be loaded again.

        Requests are read once more after it, because only CORSIA's own are held during these checks.
        """
        models = await read_models_status({"server_id": server_id})
        if models is None:
            restart.emit(server_id, "restart.skipped", status="cache_lost", reason="loaded_unknown")
            return "loaded_unknown"
        if any(isinstance(row, dict) and row.get("is_loading") for row in models):
            restart.emit(server_id, "restart.skipped", status="cache_lost", reason="busy")
            return "busy"
        return await _why_not_idle(server_id, life, "cache_lost", context, reads=1)

    life.cache_lost = False
    kept = await _drain_and_stop(server_id, life, "cache_lost", stop, timeout, context, in_use, reads=reads)
    if kept is None:
        return None
    # Only use by something else passes by itself. Any other reason could hold calls again on every try.
    life.cache_lost = kept["reason"] in ("busy", "drain_timeout")
    return {**kept, "still_serving": kept["reason"] != "stop_failed"}  # a failed stop may have signalled it


async def _prepare(
    server_id: str, life: restart.Life, recorded: str | None, wanted: str,
    stop: Callable[[dict], Awaitable[dict[str, Any]]], timeout: float, context: restart.Recovery,
) -> dict[str, Any] | None:
    await require_key(server_id)  # first, because a server that is busy or current is not started again
    current = recorded
    if current is None:
        async with asyncio.timeout(timeout):
            current = await recorded_version(server_id)
    if context.exited(life):
        return None
    if current == wanted:
        return {"restarted": False, "reason": "already_current"}

    async def replaced_meanwhile() -> str | None:
        return "already_current" if await recorded_version(server_id) == wanted else None

    return await _drain_and_stop(server_id, life, "upgrade", stop, timeout, context, replaced_meanwhile)


async def _why_not_idle(
    server_id: str, life: restart.Life, status: str, context: restart.Recovery, *, reads: int,
) -> str | None:
    """None when the server reads idle, or exited while it was asked; else why not, which is also reported."""
    from infra.carry_in_capacity import BUSY, IDLE, omlx_state

    state = await omlx_state(server_id, reads=reads)
    if state == IDLE or context.exited(life):
        return None
    reason = "busy" if state == BUSY else "not_idle"
    restart.emit(server_id, "restart.failed" if state == BUSY else "restart.skipped", status=status, reason=reason)
    return reason


async def _drain_and_stop(
    server_id: str, life: restart.Life, status: str,
    stop: Callable[[dict], Awaitable[dict[str, Any]]], timeout: float, context: restart.Recovery,
    keep_reason: Callable[[], Awaitable[str | None]], *, reads: int = 2,
) -> dict[str, Any] | None:
    """Let admitted calls finish, record the loaded models and stop; None once stopped, else why not.

    ``keep_reason`` is asked last, just before the stop: a reason leaves the server as it is.
    """
    from llm.providers.omlx_lifecycle import read_loaded

    if life.requests:
        _, pending = await asyncio.wait(life.requests, timeout=timeout)
        if context.exited(life):
            return None
        if pending:
            restart.emit(server_id, "restart.failed", status=status, reason="drain_timeout")
            return {"restarted": False, "reason": "drain_timeout"}
    async with asyncio.timeout(timeout):
        in_use = await _why_not_idle(server_id, life, status, context, reads=reads)
    if context.exited(life):
        return None
    if in_use:
        return {"restarted": False, "reason": in_use}
    async with asyncio.timeout(timeout):
        rows = await read_loaded({"server_id": server_id})
    if rows is not None:
        context.models = sorted({row["identifier"] for row in rows})
        context.complete = True
    if context.exited(life):
        return None
    if rows is None:
        restart.emit(server_id, "restart.skipped", status=status, reason="loaded_unknown")
        return {"restarted": False, "reason": "loaded_unknown"}
    async with asyncio.timeout(timeout):
        keep = await keep_reason()
    if context.exited(life):
        return None
    if keep:
        return {"restarted": False, "reason": keep}
    life.stopping = True
    try:
        async with asyncio.timeout(timeout):
            stopped = await stop({"server_id": server_id})
    except Exception:
        life.stopping = False
        raise
    if not stopped.get("ok"):
        life.stopping = False
        restart.emit(server_id, "restart.failed", status=status, reason="stop_failed")
        return {"restarted": False, "reason": "stop_failed"}
    life.drop_watch()
    life.stopping = False
    life.restarts.clear()
    return None
