"""``stalled_why`` reads a thread's last Turn, and only that one (#1298)."""

from __future__ import annotations

import sqlite3

import pytest

from infra.database import initialize_schema
from plans.wait_causes import stalled_why


def _database(turns: list[tuple[str, str]]) -> sqlite3.Connection:
    """One thread whose Turns were inserted in this order, as (status, started_at)."""
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    initialize_schema(db)
    db.execute("PRAGMA foreign_keys=OFF")
    db.executemany(
        "INSERT INTO active_turns(id,thread_id,execution_epoch,model,status,started_at,boot_epoch) "
        "VALUES (?,'worker',0,'m',?,?,'b')",
        [(f"turn-{n}", status, started_at) for n, (status, started_at) in enumerate(turns)],
    )
    return db


def _steps(turns: int) -> int:
    """SQLite steps to answer for a thread whose last of ``turns`` Turns failed."""
    db = _database([("completed", "2026-01-01")] * (turns - 1) + [("error", "2026-01-02")])
    steps = 0

    def tick() -> int:
        nonlocal steps
        steps += 1
        return 0

    db.set_progress_handler(tick, 1)
    assert stalled_why(db, "worker") == "error"
    db.set_progress_handler(None, 0)
    return steps


def test_the_read_does_not_grow_with_the_threads_turns():
    assert _steps(2_000) == _steps(20)


@pytest.mark.parametrize(("last", "why"), [("error", "error"), ("completed", None)])
def test_the_last_turn_is_the_last_one_inserted(last, why):
    # A Turn's start time is taken before its insert, so a later claim can carry an earlier one.
    earlier = "completed" if last == "error" else "error"
    db = _database([(earlier, "2026-01-01T00:00:02"), (last, "2026-01-01T00:00:01")])
    assert stalled_why(db, "worker") == why
