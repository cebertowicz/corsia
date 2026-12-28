"""A Local only agent's message is judged by the model it will run on, whatever a switch is doing.

Input admission sends a new input to a switch's destination while the switch can still finish, and
to the current model once it has failed. The hold check, comment delivery and review requests give
the same answer, and the approval names that model's provider. The send tool, admission and the
switch run unstubbed; the recipient has a Turn open, so its input queues and no model is called.
"""

from __future__ import annotations

import json

import pytest

from infra.database import get_db
from infra.model_switches import fail_switch, request_switch
from tests.event_routing_helpers import mk_thread
from tests.plan_execution_helpers import open_turn

CLOUD = "anthropic/test-cloud"
LOCAL = "omlx@srv/test-local"
WORDS = "words that stay on this Mac"

#: The recipient's model, the model it is switching to, how the switch stands, and whether to hold.
CASES = pytest.mark.parametrize("model,pending,status,held", [
    (CLOUD, None, None, True),
    (LOCAL, None, None, False),
    (CLOUD, LOCAL, "failed", True),
    (LOCAL, CLOUD, "failed", False),
    (CLOUD, LOCAL, "preparing", False),
    (LOCAL, CLOUD, "preparing", True),
])


@pytest.fixture
def switched(isolated_db):
    """Set up a Local only sender and a recipient whose switch stands as asked."""
    def build(model: str, pending: str | None, status: str | None) -> None:
        mk_thread("sender", model=LOCAL)
        mk_thread("recipient", model=model)
        db = get_db()
        try:
            db.executemany(
                "INSERT INTO models (id,provider,provider_model_id,litellm_model,display_name,backend,"
                "context_window,created_at,updated_at) VALUES (?,?,?,?,?,?,200000,'t','t')",
                [(CLOUD, "anthropic", "test-cloud", CLOUD, "Cloud", "api"),
                 (LOCAL, "omlx", "test-local", LOCAL, "Local", "network")],
            )
            db.execute(
                "INSERT INTO network_servers (id,instance_id,instance_name,port,metadata_json,"
                "last_seen_at,created_at,updated_at) "
                "VALUES ('srv','srv','srv',8000,'{\"private\": true}','t','t','t')",
            )
            db.execute("UPDATE threads SET local_only=1 WHERE id='sender'")
            db.commit()
            open_turn(db, "recipient", "busy")
            if pending is not None:
                request_switch("recipient", pending, operation_id="op", requested_at="t1", db=db)
                db.commit()
            if status == "failed":
                fail_switch("op", error="the destination could not start", db=db)
                db.commit()
        finally:
            db.close()
    return build


def _rows(sql: str) -> list[tuple]:
    db = get_db()
    try:
        return [tuple(row) for row in db.execute(sql)]
    finally:
        db.close()


async def _by_tool() -> dict:
    from tools.delegate_send import DelegateSendTool

    return json.loads(await DelegateSendTool().execute(
        "recipient", WORDS, _thread_id="sender", idempotency_key="send-1",
    ))


async def _by_route() -> dict:
    from api.delegation import send_turn

    return await send_turn(
        "recipient", "unused", {"message": WORDS, "from_thread_id": "sender", "idempotency_key": "send-1"},
    )


def _asked() -> list[tuple[str, str]]:
    """What the person is asked: the approval's question and the provider it names."""
    from plans.held_attention import queue_rows

    db = get_db()
    try:
        return [(row["detail"]["title"], row["detail"]["provider"]) for row in queue_rows(db, "user-1")]
    finally:
        db.close()


@pytest.mark.parametrize("send", [_by_tool, _by_route])
@CASES
@pytest.mark.asyncio
async def test_a_send_is_held_exactly_when_it_would_run_on_a_cloud_model(
    switched, monkeypatch, model, pending, status, held, send,
):
    async def signed_in(_credential):
        return {"id": "user-1"}

    monkeypatch.setattr("api.delegation.authenticate_async", signed_in)
    switched(model, pending, status)

    result = await send()

    accepted = _rows(f"SELECT target_model FROM messages WHERE thread_id='recipient' AND content='{WORDS}'")
    stored = _rows("SELECT text,state FROM held_replies")
    if held:
        assert (result["status"], accepted, stored) == ("held", [], [(WORDS, "held")])
        assert _asked() == [("Send T's reply to the T agent on Anthropic?", "Anthropic")]
    else:
        assert (result["status"], accepted, stored) == ("queued", [(LOCAL,)], [])


@CASES
def test_comments_and_review_requests_follow_the_same_model(switched, model, pending, status, held):
    from doceditor.comment_recipients import locality_disposition
    from doceditor.comment_visibility import visible_comment_threads
    from doceditor.review_requests import ReviewActor, _locality_refusal

    switched(model, pending, status)
    db = get_db()
    try:
        sender = db.execute("SELECT * FROM threads WHERE id='sender'").fetchone()
        comment = {"id": "c1", "author_kind": "agent", "author_thread_id": "sender"}
        requester = ReviewActor("agent", "sender", "sender", "user-1", "Sender")

        assert bool(locality_disposition(db, comment, "recipient", sender, emit=False)) is held
        assert bool(_locality_refusal(db, requester, "recipient")) is held
        if held:
            assert visible_comment_threads(db, [comment], "recipient") == []
    finally:
        db.close()


def test_a_caller_that_leaves_out_the_switch_status_is_told(isolated_db):
    """Guessing would let a failed switch's destination decide again."""
    from infra.local_only import send_needs_hold

    db = get_db()
    try:
        with pytest.raises(KeyError, match="switch_status"):
            send_needs_hold({"local_only": 1}, {"id": "r", "model": CLOUD, "pending_model": LOCAL}, db=db)
    finally:
        db.close()
