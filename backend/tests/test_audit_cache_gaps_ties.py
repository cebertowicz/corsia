"""cache_gaps: calls recorded at the same instant have one defined order.

The LAG window orders each sequence by ``created_at``. Two calls in one sequence
with the same ``created_at`` had no tie-breaker, so which one was "previous" to
the next call followed the scan order, and the next call's P term (the smaller of
its own prompt and the previous call's) changed with insertion order. The window
now breaks ties on the ledger's primary key, so the same rows always read the
same way, whatever order they were written in.
"""

from __future__ import annotations

from tests.test_audit_cache_gaps import (  # noqa: F401  (fixtures and helpers)
    _call, _connect, _row, cache_audit,
)

#: Two calls at one instant, then one 10 minutes later (the 5-60 min bin).
#: Prompt totals 1000 and 5000 differ, so the later call's P term shows which of
#: the tied pair the window took as previous: min(8000, 5000) or min(8000, 1000).
_TIED = [("u-tie-a", 1000), ("u-tie-b", 5000)]


def _seed(db, order):
    for usage_id, prompt in order:
        _call(db, usage_id, "caller", "2026-09-20T01:00:00", prompt=prompt, write=0, read=0)
    _call(db, "u-after", "caller", "2026-09-20T01:10:00", prompt=8000, write=0, read=0)


def _read_after(path, read, order):
    with _connect(path) as db:
        db.execute("DELETE FROM llm_usage WHERE id LIKE 'u-%'")
        _seed(db, order)
    return read()["rows"]


def test_tied_calls_read_the_same_in_either_insertion_order(cache_audit):
    path, read = cache_audit
    forward = _read_after(path, read, _TIED)
    backward = _read_after(path, read, list(reversed(_TIED)))
    assert forward == backward
    top = _row(forward, "top_level_agent")
    assert top["calls"]["5_to_60_min"] == 1
    # The primary key breaks the tie: u-tie-b is the later of the pair, so the
    # 10-minute call's P term is min(8000, 5000).
    assert top["target"]["P"] == 5000
