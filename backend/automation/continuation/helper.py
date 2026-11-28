"""Server side of continuation reads run in an agent pool helper.

The helper returns plain data; this module turns it back into source values.
Any pool failure raises ``HelperUnavailable`` and the runner does that step in
the server, exactly as it would with no pool. Because the helper never writes,
a step that failed there can always be redone here without a duplicate effect.
"""

from __future__ import annotations

import os

from automation.continuation.models import TriggerRequest

# Sources whose prepare read the helper runs; the server applies the writes.
PREPARE_KINDS = frozenset({"activity_ranking", "silent_child", "owed_verdict", "later_review"})
# Sources whose due() is a pure read the helper runs; the server enqueues.
DUE_KINDS = frozenset({"t0_liveness", "t1_watchdog", "t2_watch_expiry", "automation_clock"})

# The sweep's reads have no deadline in the server, so none is added here: a
# helper call waits and runs as long as the same read would in the server.
QUEUE_TIMEOUT_SECONDS: float | None = None
EXECUTION_TIMEOUT_SECONDS: float | None = None

_IDENTITY = {"agent_id": "system", "thread_id": "continuation-sweep"}


class HelperUnavailable(RuntimeError):
    """The helper could not answer this step; the server must do it."""


_enabled = False


def configure() -> None:
    """Start the shared pool at application startup and decide once whether the sweep reads in it.

    Starting creates no child; the first call spawns one. The limit is the one history
    search passes, so its start() returns this same pool.
    """
    global _enabled
    import logging

    from infra import agent_pool
    from infra.db_async import _bulk_pool

    limit = min(_bulk_pool._max_workers, agent_pool.core_ceiling())
    # Below two slots the sweep would queue behind history search for its only slot;
    # it keeps reading on the server's database lane instead.
    _enabled = limit >= 2 and agent_pool.start(limit=limit) is not None
    logging.getLogger(__name__).info("Continuation sweep reads: %s", "helper" if _enabled else "server")


def available() -> bool:
    from infra import agent_pool

    return _enabled and agent_pool.current() is not None


def _database_ref() -> dict:
    from infra.config import STATE_ROOT, WORKSPACE
    import infra.database

    path = str(infra.database.DB_PATH)
    stat = os.stat(path)
    # The roots travel with the call, as for history search, so the helper's imports
    # resolve the server's state and never fall back to a default location.
    return {"path": path, "dev": stat.st_dev, "ino": stat.st_ino,
            "workspace": str(WORKSPACE), "state_root": str(STATE_ROOT)}


async def _call(payload: dict) -> dict:
    from infra import agent_pool

    pool = agent_pool.current()
    if pool is None:
        raise HelperUnavailable("no agent pool is running")
    try:
        payload = {**payload, "db": _database_ref()}
        result = await pool.call(
            "continuation.read", payload, **_IDENTITY,
            queue_timeout=QUEUE_TIMEOUT_SECONDS,
            execution_timeout=EXECUTION_TIMEOUT_SECONDS,
        )
    except (agent_pool.PoolError, TimeoutError, OSError, ValueError) as exc:
        raise HelperUnavailable(f"{type(exc).__name__}: {exc}") from exc
    if not isinstance(result, dict) or result.get("ok") is not True:
        error = result.get("error") if isinstance(result, dict) else None
        raise HelperUnavailable(f"helper refused: {error or 'malformed result'}")
    return result


async def prepare_read(kind: str, now: str) -> tuple[object, str | None]:
    """Return (read value, None), or (None, traceback) when the source's read raised."""
    result = await _call({"step": "prepare", "kind": kind, "now": now})
    if "error" in result:
        return None, str(result["error"])
    if "value" not in result:
        raise HelperUnavailable("helper refused: malformed result")
    return result["value"], None


async def due(kinds: list[str], now: str) -> dict[str, list[TriggerRequest] | str]:
    """Return each kind's requests, or its traceback when its due() raised."""
    result = await _call({"step": "due", "kinds": kinds, "now": now})
    entries = result.get("results")
    if not isinstance(entries, list) or [e.get("kind") for e in entries] != kinds:
        raise HelperUnavailable("helper refused: malformed result")
    out: dict[str, list[TriggerRequest] | str] = {}
    try:
        for entry in entries:
            if "error" in entry:
                out[entry["kind"]] = str(entry["error"])
            else:
                out[entry["kind"]] = [TriggerRequest(**r) for r in entry["requests"]]
    except (TypeError, KeyError) as exc:
        raise HelperUnavailable(f"helper refused: {exc}") from exc
    return out
