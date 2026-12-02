"""Send read-only server work to the helper pool, or back to its existing path.

This includes agent tool bodies and warm fork-boundary projection.

The server keeps authentication, admission, identity, writes and effects; a
helper gets the parent's resolved database target and pure inputs, and answers
in one frame. The caller runs its existing path whenever this returns
``FALLBACK``: the pool is off for this machine, every slot is busy, the
request would not fit a frame, the helper declined, or the pool failed.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from infra import agent_pool

FALLBACK = object()

_use_pool = False
log = logging.getLogger(__name__)


def pool_limit() -> int:
    """The pool's one concurrency limit for all its read-only operations.

    Basis: the bulk lane's actual worker count, the lane these reads ran on, so the
    pool never runs more of them at once than that lane did; capped by the core ceiling.
    """
    from infra.db_async import bulk_worker_count

    return min(bulk_worker_count(), agent_pool.core_ceiling())


def configure() -> None:
    """Choose once at application startup whether read-only work may use the pool.

    Where the core ceiling gives fewer slots than the bulk lane has workers, every
    caller keeps its existing path for the life of the process.
    """
    from infra.db_async import bulk_worker_count

    global _use_pool
    _use_pool = agent_pool.core_ceiling() >= bulk_worker_count()
    log.info("Agent tool pool route: %s", "pool" if _use_pool else "existing lanes")


def enabled() -> bool:
    return _use_pool


def target_payload(**fields: Any) -> dict[str, Any]:
    """Pure inputs plus the parent's resolved workspace, state and database paths."""
    from infra import config, database

    return {
        "workspace": str(config.WORKSPACE), "state_root": str(config.STATE_ROOT),
        "db_path": str(database.DB_PATH), **fields,
    }


def _request_fits(operation: str, payload: Any, agent_id: str, thread_id: str) -> bool:
    identity = {"call_id": "0" * 32, "agent_id": agent_id, "thread_id": thread_id}
    request = {"version": 1, "type": "call", "identity": identity, "operation": operation, "payload": payload}
    try:
        size = len(json.dumps(request, allow_nan=False, separators=(",", ":")).encode())
    except (TypeError, ValueError, UnicodeError):
        return False
    return size <= agent_pool.MAX_FRAME


async def call(operation: str, payload: dict[str, Any], *, agent_id: str, thread_id: str) -> Any:
    """The helper's answer, or ``FALLBACK``. Never waits for a slot; no deadline.

    A tool caller takes a slot only when one is free and no SearchHistory call is
    waiting for one; otherwise it goes straight back to the lane it would have used,
    so a tool never waits and never takes a freed slot ahead of a waiting search. A
    search can still wait for a tool body already running in a shared slot. No queue
    or execution deadline is added; cancellation stops the helper and propagates.
    """
    if not _use_pool:
        return FALLBACK
    if not _request_fits(operation, payload, agent_id, thread_id):
        log.info("Agent pool %s: request does not fit a frame; running on the server", operation)
        return FALLBACK
    try:
        pool = agent_pool.start(limit=pool_limit())
        if pool is None:  # the application is shutting down
            return FALLBACK
        answer = await pool.call(
            operation, payload, agent_id=agent_id, thread_id=thread_id,
            queue_timeout=None, execution_timeout=None, wait_for_slot=False,
        )
    except agent_pool.PoolSaturated:
        return FALLBACK
    except (agent_pool.PoolError, OSError, ValueError) as exc:
        log.warning("Agent pool %s failed; running on the server: %s: %s",
                    operation, type(exc).__name__, exc)
        return FALLBACK
    if not isinstance(answer, dict):
        log.warning("Agent pool %s returned an invalid answer; running on the server", operation)
        return FALLBACK
    if "declined" in answer:
        log.info("Agent pool %s declined (%s); running on the server", operation, answer["declined"])
        return FALLBACK
    if "fallback" in answer:
        log.warning("Agent pool %s failed in the helper; running on the server: %s", operation, answer["fallback"])
        return FALLBACK
    return answer
