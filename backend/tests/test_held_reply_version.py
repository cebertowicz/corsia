"""A hand-over held for the person's approval keeps its version, so approval can deliver it.

The hold, the approval route and the delivery are the real ones; only the transport that
sends the message is answered, as in the restart test beside it.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from automation import public
from automation import script_schedules as store
from delegation_fixtures import deleg_db  # noqa: F401
from plans import review_settle_script as script, service
from tests.input_write_helpers import sent_within
from tests.review_settle_helpers import AUTHOR, TWO, build_done, harvest, run, submit, thread

pytestmark = pytest.mark.asyncio

USER = {"id": "user-1", "kind": "session"}


@pytest.fixture
def held_review(deleg_db, monkeypatch, tmp_path):
    """A script-settled review step ready to be handed over, with every send held for the person."""
    db = deleg_db
    monkeypatch.setattr("infra.conductor.get_scope_coordinator", lambda scope, db=None: "coordinator")
    monkeypatch.setattr(public, "get_scope_coordinator", lambda scope, db=None: "coordinator")
    monkeypatch.setattr(public, "_wake_sweep", lambda items: None)
    db.execute("INSERT OR IGNORE INTO projects (id,name,created_at,updated_at) VALUES ('project-1','P','t','t')")
    thread(db, AUTHOR, spawned_by=None)
    thread(db, "coordinator", spawned_by=None)
    path = tmp_path / "check_totals.py"
    path.write_text("print('ok')")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    store.create_script(
        "coordinator", "project-1", script_path=path, script_sha256=store.file_sha256(path),
        cadence_seconds=None, series=[], timeout_seconds=5, now=now, db=db, settle_name="check-totals",
    )
    plan, _phase, steps = run(db, [TWO[0], {**TWO[1], "settle": "check-totals"}])
    build_done(db, plan.id, steps["build"])
    thread(db, "reviewer")
    service.transition_node(steps["review"], "active", db=db)
    db.commit()
    delivered: list[str] = []

    async def _send(thread_id, _row, text, *, within=None, **_kwargs):
        sent_within(within, thread_id, text, db=db)
        delivered.append(thread_id)
        return type("Sent", (), {"driver": "turn_engine", "duplicate": False})()

    monkeypatch.setattr("tools.delegation.send_thread_input", _send)
    monkeypatch.setattr("tools.delegate_send.send_needs_hold", lambda *_args, **_kwargs: True)
    monkeypatch.setattr("tools.delegate_send.native_send_scope_error", lambda **_kwargs: None)
    monkeypatch.setattr("api.held_replies.native_send_scope_error", lambda **_kwargs: None)
    return db, steps["review"], delivered


async def _hold(step: str, **kwargs) -> str:
    from tools.delegate_send import DelegateSendTool

    held = json.loads(await DelegateSendTool().execute(
        "reviewer", "Please review.", _thread_id=AUTHOR, plan_node_id=step, **kwargs,
    ))
    assert held["status"] == "held", held
    return held["held_reply_id"]


async def test_an_approved_hand_over_to_a_script_settled_step_settles_on_its_version(held_review):
    from api import held_replies as held_api

    db, step, delivered = held_review
    held_id = await _hold(step, version="v1")

    approved = await held_api._claim_and_approve(held_id, USER)

    assert approved["state"] == "sent", approved
    assert delivered == ["reviewer"]
    assert service._node_row(db, step)["spawned_thread_id"] == "reviewer"
    # The reviewer returns a verdict; the harvest queues the settle with the version the hand-over named.
    submitted, _leaf = submit(db, "reviewer", verdict="pass")
    assert isinstance(submitted, dict), submitted
    assert step in harvest(db)
    (pending,) = db.execute(
        "SELECT payload_json FROM plan_node_events WHERE node_id=? AND event=?", (step, script.PENDING),
    ).fetchall()
    assert json.loads(pending["payload_json"])["version"] == "v1"


async def test_a_held_reply_with_no_version_delivers_as_before(held_review):
    from api import held_replies as held_api
    from tools.delegate_send import DelegateSendTool

    db, _step, delivered = held_review
    held = json.loads(await DelegateSendTool().execute("reviewer", "A note.", _thread_id=AUTHOR))
    assert db.execute("SELECT version FROM held_replies").fetchone()[0] is None

    approved = await held_api._claim_and_approve(held["held_reply_id"], USER)

    assert approved["state"] == "sent", approved
    assert delivered == ["reviewer"]
