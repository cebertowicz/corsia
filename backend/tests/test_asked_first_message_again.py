"""Retry on a new worker's first message sends the stored words again, after an edit whose notice was lost.

The copy in it is out of date by then. It says when it is from and that the read wins, and the read is current.
"""

from __future__ import annotations

import json

import pytest

from delegation_fixtures import deleg_db  # noqa: F401
from infra.thread_driver import finish_turn
from infra.thread_inputs import start_idle_turn
from tests.asked_helpers import AS_OF, DONE
from tests.test_asked_change_notice import edit, notices
from tests.test_hand_over_one_write import native  # noqa: F401

pytestmark = pytest.mark.asyncio

NEW_DONE = "Both days, with the working shown."


def _first(db, worker: str):
    """The message the worker was started with, in whichever row now holds it."""
    return db.execute(
        "SELECT id,content,delivery_state FROM messages WHERE thread_id=? AND content LIKE '%do the work%' "
        "ORDER BY rowid DESC LIMIT 1", (worker,)).fetchone()


@pytest.mark.parametrize("title", ["Estimate", "Review"])
async def test_a_first_message_sent_again_says_the_read_wins(native, monkeypatch, title):  # noqa: F811
    from api.thread_inbox_actions import retry_thread_delivery_now
    from infra import shutdown_claims
    from tools.plans import PlanReadTool

    whole, node_id = native.work(title)
    with monkeypatch.context() as held:
        held.setattr(shutdown_claims, "holds_new_turns", lambda **_scope: True)
        worker = json.loads(await native.delegate(node_id))["thread_id"]
    edit(native.db, whole, acceptance_criteria=NEW_DONE)

    # One turn takes the message and the notice behind it, and its start fails: both are spent.
    assert start_idle_turn(worker, turn_id="turn-1", boot_epoch="boot", started_at="t", db=native.db) is not None
    native.db.commit()
    finish_turn("turn-1", outcome="error", ended_at="t", successor_turn_id="turn-2", boot_epoch="boot",
                error="the model did not start", db=native.db)
    native.db.commit()
    await retry_thread_delivery_now(worker, _first(native.db, worker)["id"], "u-test")

    again = _first(native.db, worker)
    assert again["delivery_state"] in ("queued", "claimed", "in_flight")
    assert DONE in again["content"] and NEW_DONE not in again["content"]
    assert not [row for row in notices(native.db, worker) if row["delivery_state"] == "queued"]
    assert AS_OF in again["content"] and "you'll be sent" not in again["content"]

    read = str(await PlanReadTool().execute(thread_id=native.caller, node_id=node_id, _thread_id=worker))
    assert NEW_DONE in read and DONE not in read
