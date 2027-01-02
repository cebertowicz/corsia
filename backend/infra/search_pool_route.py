"""Select SearchHistory's bulk executor and bound its pool frames."""

import json
import logging

from infra import agent_pool

_use_pool = False


def configure():
    """Choose the bulk executor once at application startup."""
    global _use_pool
    # Cold helper startup costs seconds more; stay in-process until it is close.
    _use_pool = False
    logging.getLogger(__name__).info("SearchHistory bulk route: %s", "pool" if _use_pool else "bulk")


def eligible(payload, agent_id, thread_id):
    """Return route and encoded request size, before dispatch and without retry."""
    if not _use_pool:
        return False, 0, "core ceiling"
    identity = {"call_id": "0" * 32, "agent_id": agent_id, "thread_id": thread_id}
    request = {"version": 1, "type": "call", "identity": identity,
               "operation": "search_history", "payload": payload}
    try:
        size = len(json.dumps(request, allow_nan=False, separators=(",", ":")).encode())
    except (ValueError, TypeError, UnicodeError):
        return False, 0, "request not encodable"
    if size > agent_pool.MAX_FRAME:
        return False, size, "request too large"
    # A SQLite rowid is signed int64 (20 JSON bytes), a finite float64 has at
    # most 24 characters in Python's JSON representation, and the digest takes
    # 34 bytes including quotes. Include brackets and all commas: 83 bytes/row.
    empty = {"version": 1, "type": "result", "identity": identity,
             "payload": {"matches": []}}
    envelope = len(json.dumps(empty, allow_nan=False, separators=(",", ":")).encode())
    maximum = (agent_pool.MAX_FRAME - envelope) // 83
    limit = payload["limit"]
    if not isinstance(limit, int) or limit <= 0 or limit > maximum:
        return False, size, "result bound"
    return True, size, "pool"
