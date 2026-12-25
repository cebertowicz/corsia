"""Reporting a call's lost usage costs the same however long its chat is.

The report runs inside the write transaction, so whatever it reads holds every other save.
"""

from __future__ import annotations

import pytest

from external_harness_usage_helpers import bind_plan_turn, persist_turn
from infra.database import get_db, write_transaction
from plans import usage_calls


def _report(key: str | None, *, turn_id: str | None = "turn-1", reason: str = "model_unknown") -> None:
    usage_calls._report_defect("worker", BINDING, turn_id, key, reason=reason, detail="lost")


BINDING: dict = {}


@pytest.fixture
def node_id(isolated_db, monkeypatch) -> str:
    persist_turn("worker", "turn-1")
    _plan, node, *_rest = bind_plan_turn("worker", "turn-1")
    monkeypatch.setitem(BINDING, "plan_node_id", node)
    return node


def _count(sql: str, *args) -> int:
    db = get_db()
    try:
        return db.execute(sql, args).fetchone()[0]
    finally:
        db.close()


def _receipts() -> int:
    return _count("SELECT COUNT(*) FROM messages WHERE metadata LIKE '%usage.recording_failed%'")


def _events(node: str) -> int:
    return _count(
        "SELECT COUNT(*) FROM plan_node_events WHERE node_id=? AND event='usage_recording_failed'", node,
    )


def _steps(monkeypatch, key: str | None, turn_id: str | None) -> int:
    """SQLite VM steps one report takes inside its write transaction."""
    from contextlib import contextmanager

    steps = 0

    def count() -> int:
        nonlocal steps
        steps += 1
        return 0

    @contextmanager
    def counted(db, **options):
        with write_transaction(db, **options) as connection:
            connection.set_progress_handler(count, 1)
            try:
                yield connection
            finally:
                connection.set_progress_handler(None, 0)

    with monkeypatch.context() as patch:
        patch.setattr(usage_calls, "write_transaction", counted)
        _report(key, turn_id=turn_id)
    assert steps
    return steps


@pytest.mark.parametrize("turn_id", ("turn-1", None))
def test_a_report_costs_the_same_however_long_the_chat_is(node_id, monkeypatch, turn_id):
    _report("first", turn_id=turn_id)  # the first report also creates rows the later ones reuse
    short = _steps(monkeypatch, "short", turn_id)
    with write_transaction(None, scope="test_long_chat") as db:
        db.executemany(
            "INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq) "
            "VALUES (?,'worker','system','old','{\"type\": \"note\"}','2026-12-24T00:00:00+00:00',?)",
            [(f"old-{index}", 1_000_000 + index) for index in range(4000)],
        )
    assert _steps(monkeypatch, "long", turn_id) < short + 500


def test_a_repeated_report_leaves_one_receipt_and_one_event(node_id):
    _report("call-1")
    _report("call-1")
    assert (_receipts(), _events(node_id)) == (1, 1)


def test_another_call_turn_or_reason_is_another_defect(node_id):
    _report("call-1")
    _report("call-2")
    _report("call-1", turn_id="turn-2")
    _report("call-1", reason="persist_failed")
    assert (_receipts(), _events(node_id)) == (4, 4)


@pytest.mark.parametrize(("key", "turn_id"), ((None, "turn-1"), ("fork:binding", None)))
def test_a_call_nothing_identifies_is_noted_each_time(node_id, key, turn_id):
    """Two such reports may be two losses, so the owner sees both; the task's log keeps one of an exact repeat."""
    _report(key, turn_id=turn_id)
    _report(key, turn_id=turn_id)
    assert (_receipts(), _events(node_id)) == (2, 1)
