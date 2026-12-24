"""Replaying webhooks held during a restart does its SQLite work on the DB pool.

The replay runs while the app is already answering. A write opened on the event
loop would make every request wait behind any other writer (#4484).
"""

from __future__ import annotations

import json

import pytest

from infra.database import get_db
from infra.db_loop_guard import LOOP_WRITE_STRICT_ENV
from infra.webhook_delivery_log import record_delivery
from tests.event_loop_blocking import blocking_work_on_event_loop

ISSUE_OPENED = {
    "action": "opened", "repository": {"full_name": "owner/repo"}, "sender": {"login": "outside"},
    "issue": {"number": 9, "user": {"login": "outside"}, "title": "t"},
}


def _hold(delivery_id: str, payload: object) -> None:
    record_delivery(
        event_type="issues", action="opened", delivery_id=delivery_id,
        repo="owner/repo", payload=payload, status="held_restart",
    )


def _rows() -> dict[str, tuple[str, str | None, bool]]:
    db = get_db()
    try:
        return {
            row["delivery_id"]: (row["status"], row["error"], row["payload_json"] is not None)
            for row in db.execute("SELECT * FROM webhook_deliveries")
        }
    finally:
        db.close()


@pytest.mark.asyncio
async def test_every_replay_outcome_is_recorded_off_the_event_loop(isolated_db, monkeypatch):
    """One delivery is routed, one can never be, and one fails for now: each settles on the pool."""
    from automation import restart_webhooks

    _hold("routed", ISSUE_OPENED)
    _hold("poison", {})
    _hold("failing", ISSUE_OPENED)
    db = get_db()
    try:
        db.execute("UPDATE webhook_deliveries SET payload_json='[]' WHERE delivery_id='poison'")
        db.commit()
    finally:
        db.close()

    route = restart_webhooks.dispatch_github_webhook_for_replay

    async def route_or_fail(event_type, payload, *, delivery_id):
        if delivery_id == "failing":
            raise RuntimeError("routing is not ready")
        return await route(event_type, payload, delivery_id=delivery_id)

    monkeypatch.setattr(restart_webhooks, "dispatch_github_webhook_for_replay", route_or_fail)
    monkeypatch.setenv(LOOP_WRITE_STRICT_ENV, "1")

    with blocking_work_on_event_loop(monkeypatch) as blocking:
        outcome = await restart_webhooks.replay_held_webhooks()

    assert [entry for entry in blocking if "restart_webhooks" in entry] == []
    assert outcome == {"replayed": ["routed"], "dead_lettered": ["poison"], "retryable": ["failing"]}
    assert _rows() == {
        "routed": ("dispatched", None, False),
        "poison": ("dead_letter_restart", "stored webhook payload is not an object", True),
        "failing": ("retryable_restart", "routing is not ready", True),
    }
    db = get_db()
    try:
        dead = db.execute("SELECT external_id, payload_json FROM dead_letter_events").fetchall()
    finally:
        db.close()
    assert [(row["external_id"], json.loads(row["payload_json"])) for row in dead] == [("poison", [])]
