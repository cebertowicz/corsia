"""Replace a running managed oMLX under the recovery owner: for a new build, or to get its cache back."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from llm.providers import omlx_restart as restart
from llm.providers.omlx_settings import require_key

KeepReason = Callable[[], Awaitable[str | None]]  # why the server must be left running, or None
Stop = Callable[[dict, KeepReason], Awaitable[dict[str, Any]]]


async def recorded_version(server_id: str) -> str | None:
    """Read the running build from the supervisor's authoritative spawn record."""
    from infra.config import RUNTIME_DIR
    from infra.db_async import run_in_db
    from llm.providers.omlx_process import recorded_omlx_version

    return await run_in_db(recorded_omlx_version, RUNTIME_DIR, server_id)


def schedule_upgrade(
    server_id: str, life: restart.Life | None, recorded: str | None, wanted: str,
    stop: Stop, start: Callable[[dict], Awaitable[dict[str, Any]]],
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
    stop: Stop, start: Callable[[dict], Awaitable[dict[str, Any]]],
    tail_log: Callable[[str], str], timeout: float, *, again: bool = False,
) -> asyncio.Task | None:
    """Restart a server that lost its disk cache; one CORSIA doesn't run, or is stopping or replacing, is left alone.

    ``again`` asks only for a process whose loss was found earlier and that was left running then.
    """
    from llm.network_discovery import get_loaded_model_ids

    if life is None or life.stopping or life.restart is not None or (again and not life.cache_lost):
        return None
    restart.prune_restart_window(life)
    prepare = partial(_prepare_cache_restart, server_id, life, stop, timeout)
    return restart.schedule(
        server_id, life,
        restart.recover(server_id, life, "cache_lost", sorted(get_loaded_model_ids(server_id)), life.exit_generation,
                        start, tail_log, timeout=timeout, prepare=prepare),
        hold_requests=True, cache_restart=True,
    )


async def _prepare_cache_restart(
    server_id: str, life: restart.Life, stop: Stop, timeout: float, context: restart.Recovery,
) -> dict[str, Any] | None:
    """Stop the server once idle. One that was left alone still answers, so held calls go on to it."""
    from llm.providers.omlx_public_probe import read_status, status_in_use

    async def in_use() -> str | None:
        """One answer from oMLX says all three: no request, no model loading, and the models to load again."""
        status = await read_status(server_id)
        used, loaded = status_in_use(status), status.get("loaded_models")
        if used is False and isinstance(loaded, list):
            context.models = sorted(loaded)
            return None
        reason = "busy" if used else "not_idle"
        if not context.exited(life):
            restart.emit(server_id, "restart.skipped", status="cache_lost", reason=reason)
        return reason

    life.cache_lost = False
    kept = await _drain_and_stop(server_id, life, "cache_lost", stop, timeout, context, in_use)
    if kept is None:
        return None
    # Only use by something else passes by itself. Any other reason could hold calls again on every try.
    life.cache_lost = kept["reason"] in ("busy", "drain_timeout")
    return {**kept, "still_serving": kept["reason"] != "stop_failed"}  # a failed stop may have signalled it


async def _prepare(
    server_id: str, life: restart.Life, recorded: str | None, wanted: str,
    stop: Stop, timeout: float, context: restart.Recovery,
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


async def _drain_and_stop(
    server_id: str, life: restart.Life, status: str,
    stop: Stop, timeout: float, context: restart.Recovery,
    keep_reason: KeepReason,
) -> dict[str, Any] | None:
    """Let admitted calls finish, record the loaded models and stop; None once stopped, else why not.

    The stop asks ``keep_reason`` when only the signal is left: a reason leaves the server as it is.
    """
    from infra.carry_in_capacity import BUSY, IDLE, omlx_state
    from llm.providers.omlx_lifecycle import read_loaded

    async def last_look() -> str | None:
        now = asyncio.get_running_loop().time
        left = (limit.when() or now()) - now()
        limit.reschedule(now() + timeout)  # the question has its own time, and the stop goes on with what it had left
        keep = await keep_reason()
        limit.reschedule(now() + left)
        if context.exited(life):  # a crash while it was asked is recovered as one
            return "exited"
        if keep is None:
            life.stopping = True  # announced only now, so that no earlier exit passes for this stop's own
        return keep

    if life.requests:
        _, pending = await asyncio.wait(life.requests, timeout=timeout)
        if context.exited(life):
            return None
        if pending:
            restart.emit(server_id, "restart.failed", status=status, reason="drain_timeout")
            return {"restarted": False, "reason": "drain_timeout"}
    async with asyncio.timeout(timeout):
        state = await omlx_state(server_id, reads=2)
    if context.exited(life):
        return None
    if state != IDLE:
        reason = "busy" if state == BUSY else "not_idle"
        restart.emit(server_id, "restart.failed" if state == BUSY else "restart.skipped", status=status, reason=reason)
        return {"restarted": False, "reason": reason}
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
    try:
        async with asyncio.timeout(timeout) as limit:
            stopped = await stop({"server_id": server_id}, last_look)
    except Exception:
        life.stopping = False
        raise
    if context.exited(life):
        return None
    if keep := stopped.get("kept"):
        return {"restarted": False, "reason": keep}
    if not stopped.get("ok"):
        life.stopping = False
        restart.emit(server_id, "restart.failed", status=status, reason="stop_failed")
        return {"restarted": False, "reason": "stop_failed"}
    life.drop_watch()
    life.stopping = False
    life.restarts.clear()
    return None
