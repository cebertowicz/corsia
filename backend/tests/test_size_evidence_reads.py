"""The size read looks for a task's newest evidence only when the task has a rating (#3437)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from tests.plan_writer_authorizer import raw_plan_seed
from tests.test_size_rating import OWNER, _db, _import, _nodes, _rows, _thread

TASKS = 20


def _steps_as_history_grows(rated: int) -> tuple[int, int]:
    """SQLite steps of the size read before and after every task gains 20 plan events.

    The new events are later than the task's evidence and carry none, so a look-up for the
    newest evidence has to pass all of them.
    """
    from api.measurement_queries import prepare_outcome_periods
    from api.measurement_size import _sized_nodes
    from core.measurement_scope import resolve_grain

    db = _db()
    _thread(db, "root")
    ids = _nodes(db, "root", TASKS, evidence=True)
    if rated:
        _import(db, _rows(db, ids[:rated]))
    grain = resolve_grain("weeks", "UTC", now=datetime(2026, 9, 29, 12, tzinfo=timezone.utc))
    params = {"user_id": OWNER, "scope_project": "all", "scope_agent": None, "grain": grain}
    prepare_outcome_periods(db, params)

    def steps() -> int:
        count = 0

        def tick() -> int:
            nonlocal count
            count += 1
            return 0

        db.set_progress_handler(tick, 1)
        assert len(_sized_nodes(db, params)) == TASKS
        db.set_progress_handler(None, 0)
        return count

    steps()  # The first read also loads the schema.
    before = steps()
    with raw_plan_seed(db):
        db.executemany(
            "INSERT INTO plan_node_events (id,node_id,provenance,event,payload_json,created_at) "
            "VALUES (?,?,'test','note',?,'2026-09-29T00:00:00Z')",
            [(f"{node}-{n}", node, json.dumps({"note": "n"})) for node in ids for n in range(20)],
        )
    after = steps()
    db.close()
    return before, after


def test_unrated_tasks_cost_the_same_however_long_their_history(isolated_db, measurement_clock):
    before, after = _steps_as_history_grows(rated=0)
    assert after == before


def test_only_rated_tasks_have_their_history_read(isolated_db, measurement_clock):
    before, after = _steps_as_history_grows(rated=1)
    one = after - before
    assert one > 0
    # Twenty events, a few dozen steps each: one task's history, not all twenty tasks'.
    assert one < 20 * 60
