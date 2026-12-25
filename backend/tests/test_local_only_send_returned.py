"""A queued message from a Local only agent waits for the person when a switch moves it to a cloud model.

A message accepted for a local model runs on another one when a switch takes the queue along, fails or
is replaced. If that model is a cloud one, the message leaves the queue and waits for the person,
as it would have if it were sent now. The send tool, admission, the switch and the approval run
unstubbed; both threads have a Turn open, so inputs queue and no model is called.
"""

from __future__ import annotations

import json

import pytest

from infra.database import get_db
from infra.input_admission import accept_thread_input
from infra.model_switch_inputs import next_input_model
from infra.model_switches import read_switch, request_switch
from tests.plan_execution_helpers import finish_turn, open_turn
from tests.test_local_only_send_after_switch import (  # noqa: F401
    CASES, CLOUD, LOCAL, WORDS, _asked, _by_route, _by_tool, _rows, switched,
)

OTHER_LOCAL = "omlx@srv/test-other"
OTHER_CLOUD = "anthropic/test-cloud-2"
QUEUE = (
    "SELECT content,target_model FROM messages WHERE thread_id='recipient' AND input_order IS NOT NULL "
    "AND content NOT LIKE '[PASSIVE CONTEXT DIGEST]%' ORDER BY input_order"
)
HELD = "SELECT text,state FROM held_replies ORDER BY created_at"
TOLD = "SELECT content FROM messages WHERE thread_id='sender' AND content LIKE '[EVENT: held_reply%' ORDER BY input_order"


async def _fails() -> None:
    from thread.model_pending import _fail_switch

    await _fail_switch(read_switch("recipient"), "the destination could not start")


def _replaced_by(model: str):
    async def replaced() -> None:
        from thread.model import switch_model

        await switch_model("recipient", model, user_id="user-1", actor_kind="user", actor_id=None, reason="test")
    return replaced


#: Each way a switch to a local model can hand its queued inputs to a cloud model.
TURNS_TO_CLOUD = pytest.mark.parametrize("change", [_fails, _replaced_by(CLOUD)], ids=["failed", "replaced"])


@pytest.fixture(autouse=True)
def no_boundary(monkeypatch):
    """The open Turns are rows with no process behind them, so nothing can be asked to pause."""
    async def asked(_thread_id):
        return None

    monkeypatch.setattr("infra.thread_execution._request_active_boundary", asked)


@pytest.fixture
def switching(switched, monkeypatch):  # noqa: F811
    """Set up a cloud recipient that is switching to a local model, and record its page's events."""
    from infra import state

    events: list[dict] = []
    monkeypatch.setattr(state, "broadcast_to_thread", lambda _thread, event, **_kw: events.append(event))
    switched(CLOUD, LOCAL, "preparing")
    db = get_db()
    try:
        db.execute(
            "INSERT INTO models (id,provider,provider_model_id,litellm_model,display_name,backend,"
            "context_window,created_at,updated_at) "
            "VALUES (?,'omlx','test-other',?,'Other','network',200000,'t','t')", (OTHER_LOCAL, OTHER_LOCAL),
        )
        db.commit()
        open_turn(db, "sender", "busy-sender")
    finally:
        db.close()
    return events


def _person_says(text: str) -> None:
    db = get_db()
    try:
        accept_thread_input("recipient", role="user", content=text, intent="apply_now", message_id=text, db=db)
        db.commit()
    finally:
        db.close()


async def _approve() -> dict:
    from api.held_replies import _claim_and_approve

    [(held_id,)] = _rows("SELECT id FROM held_replies WHERE state='held'")
    return await _claim_and_approve(held_id, {"id": "user-1"})


@TURNS_TO_CLOUD
@pytest.mark.asyncio
async def test_a_queued_message_waits_for_the_person_and_the_rest_keep_their_order(switching, change):
    _person_says("first")
    assert (await _by_tool())["status"] == "queued"
    _person_says("last")
    switching.clear()

    await change()

    assert _rows(QUEUE) == [("first", CLOUD), ("last", CLOUD)]
    assert _rows(HELD) == [(WORDS, "held")]
    assert _asked() == [("Send T's reply to the T agent on Anthropic?", "Anthropic")]
    [(told,)] = _rows(TOLD)
    assert "Your reply to the T agent is waiting for the person's approval, so do not send it again" in told
    [swap] = [event for event in switching if event["type"] == "messages_replaced"]
    assert (swap["removed_message_ids"], swap["message"]["metadata"]["type"]) == (["send-1"], "held_reply_note")


@TURNS_TO_CLOUD
@pytest.mark.asyncio
async def test_approval_delivers_it_once(switching, change):
    await _by_tool()
    await change()

    assert (await _approve())["state"] == "sent"

    assert _rows(QUEUE) == [(WORDS, CLOUD)]
    assert _rows(HELD) == [("", "sent")]
    # The page keeps the removed id out of the chat, so the delivery needs one of its own.
    assert _rows("SELECT id FROM messages WHERE id='send-1'") == []


@pytest.mark.parametrize("key", ["send-1", None])
@TURNS_TO_CLOUD
@pytest.mark.asyncio
async def test_a_message_the_person_approved_is_never_held_again(switched, change, key):  # noqa: F811
    from tools.delegate_send import DelegateSendTool

    switched(CLOUD, None, None)
    held = json.loads(await DelegateSendTool().execute("recipient", WORDS, _thread_id="sender", idempotency_key=key))
    assert held["status"] == "held"
    db = get_db()
    try:
        open_turn(db, "sender", "busy-sender")
        request_switch("recipient", LOCAL, operation_id="op", requested_at="t1", db=db)
        db.commit()
    finally:
        db.close()
    await _approve()
    assert _rows(QUEUE) == [(WORDS, LOCAL)]

    await change()

    assert _rows(QUEUE) == [(WORDS, CLOUD)]
    assert _rows(HELD) == [("", "sent")]


@pytest.mark.parametrize("key", ["send-1", None])
@TURNS_TO_CLOUD
@pytest.mark.asyncio
async def test_an_approval_a_restart_interrupted_still_counts(switched, change, key):  # noqa: F811
    """Its message was already queued, so the person approves once more and it still arrives once."""
    from api.held_replies import _deliver, _load
    from infra.held_replies import recover_interrupted, settle
    from tools.delegate_send import DelegateSendTool

    switched(CLOUD, None, None)
    held = json.loads(await DelegateSendTool().execute("recipient", WORDS, _thread_id="sender", idempotency_key=key))
    db = get_db()
    try:
        open_turn(db, "sender", "busy-sender")
        request_switch("recipient", LOCAL, operation_id="op", requested_at="t1", db=db)
        db.commit()
    finally:
        db.close()
    row, sender, recipient, _name = _load(held["held_reply_id"], "user-1")
    assert settle(row["id"], expect="held", state="approved")
    assert (await _deliver(row, sender, recipient))["status"] == "queued"
    recover_interrupted()

    await change()

    assert _rows(HELD) == [(WORDS, "held")]
    assert (await _approve())["state"] == "sent"
    assert _rows(QUEUE) == [(WORDS, CLOUD)]


@pytest.mark.parametrize("answer", ["held", "declined", "sent"])
@pytest.mark.parametrize("now_on", [CLOUD, LOCAL])
@pytest.mark.parametrize("send", [_by_tool, _by_route])
@TURNS_TO_CLOUD
@pytest.mark.asyncio
async def test_a_retry_gets_the_answer_of_the_message_taken_back(switching, monkeypatch, change, send, now_on, answer):
    async def signed_in(_credential):
        return {"id": "user-1"}

    monkeypatch.setattr("api.delegation.authenticate_async", signed_in)
    assert (await send())["status"] == "queued"
    await change()
    if answer == "sent":
        await _approve()
    elif answer == "declined":
        from api.held_replies import _claim_and_decline

        [(held_id,)] = _rows("SELECT id FROM held_replies")
        await _claim_and_decline(held_id, {"id": "user-1"})
    db = get_db()
    try:
        db.execute("UPDATE threads SET model=?,pending_model=NULL,switch_status=NULL WHERE id='recipient'", (now_on,))
        db.commit()
    finally:
        db.close()
    before = _rows(QUEUE)

    assert (await send())["status"] == answer

    assert _rows(QUEUE) == before
    assert [state for _text, state in _rows(HELD)] == [answer]


@pytest.mark.parametrize("destination", [CLOUD, OTHER_CLOUD])
@pytest.mark.asyncio
async def test_a_message_still_on_the_source_is_checked_when_the_switch_is_replaced(switched, destination):  # noqa: F811
    """It was accepted for the local source; the new switch takes it along because the source can't run."""
    switched(LOCAL, CLOUD, "failed")
    db = get_db()
    try:
        open_turn(db, "sender", "busy-sender")
        db.execute(
            "INSERT INTO models (id,provider,provider_model_id,litellm_model,display_name,backend,"
            "context_window,created_at,updated_at) "
            "VALUES (?,'anthropic','test-cloud-2',?,'Cloud 2','api',200000,'t','t')", (OTHER_CLOUD, OTHER_CLOUD),
        )
        db.commit()
        _person_says("first")
        assert (await _by_tool())["status"] == "queued"
        _person_says("last")
        assert _rows(QUEUE) == [("first", LOCAL), (WORDS, LOCAL), ("last", LOCAL)]
        finish_turn(db, "busy")
        db.execute("UPDATE messages SET write_outcome='proved_no_write' WHERE id='first'")
        db.commit()

        request = request_switch("recipient", destination, operation_id="again", requested_at="t2", db=db)
        db.commit()
    finally:
        db.close()

    assert _rows(QUEUE) == [("first", destination), ("last", destination)]
    assert _rows(HELD) == [(WORDS, "held")]
    assert [held["removed_message_id"] for held in request.held_sends] == ["send-1"]


async def _asked_first(_choose) -> None:
    """The source can't run its next input, and then the person picks the cloud model."""
    _source_stops()
    await _replaced_by(CLOUD)()


async def _asked_again(choose) -> None:
    await choose()
    _source_stops()
    await _replaced_by(CLOUD)()


async def _turn_ends(choose) -> None:
    from infra.thread_driver import finish_turn as end_turn
    from infra.thread_execution import drive_terminal_settlement

    await choose()
    _refused()
    db = get_db()
    try:
        settlement = end_turn("busy", outcome="completed", ended_at="t3", successor_turn_id="next",
                              boot_epoch="test", db=db)
        db.commit()
    finally:
        db.close()
    assert settlement.successor is None
    await drive_terminal_settlement(settlement)


async def _thread_wakes(choose) -> None:
    from infra.thread_execution import drive_thread

    await choose()
    _source_stops()
    await drive_thread("recipient")


async def _switch_is_driven(choose) -> None:
    from thread.model_pending import drive_pending_model_switch

    await choose()
    _source_stops()
    await drive_pending_model_switch("recipient")


async def _picks_cloud() -> None:
    await _replaced_by(CLOUD)()


async def _picks_local_then_cloud() -> None:
    await _replaced_by(OTHER_LOCAL)()
    await _replaced_by(CLOUD)()


def _refused() -> None:
    """The next input on the source was refused before anything was written."""
    db = get_db()
    try:
        db.execute("UPDATE messages SET write_outcome='proved_no_write' WHERE id='first'")
        db.commit()
    finally:
        db.close()


def _source_stops() -> None:
    _refused()
    db = get_db()
    try:
        finish_turn(db, "busy")
    finally:
        db.close()


@pytest.fixture
def on_local(switched, monkeypatch):  # noqa: F811
    """A recipient on a local model with a turn open, and nothing that would start the new model."""
    from infra import state
    from thread.model_state import ModelSwitchSuperseded

    events: list[dict] = []

    async def stop(_request):
        raise ModelSwitchSuperseded("the test ends before the new model starts")

    monkeypatch.setattr(state, "broadcast_to_thread", lambda _thread, event, **_kw: events.append(event))
    monkeypatch.setattr("thread.model_pending._commit_fitting_switch", stop)
    switched(LOCAL, None, None)
    db = get_db()
    try:
        db.execute(
            "INSERT INTO models (id,provider,provider_model_id,litellm_model,display_name,backend,"
            "context_window,created_at,updated_at) "
            "VALUES (?,'omlx','test-other',?,'Other','network',200000,'t','t')", (OTHER_LOCAL, OTHER_LOCAL),
        )
        db.commit()
        open_turn(db, "sender", "busy-sender")
    finally:
        db.close()
    return events


#: Every moment a switch takes the source's unread inputs along, for a first switch and a replaced one.
LATER_MOVES = pytest.mark.parametrize("move,choose", [
    (_asked_first, None),
    *[(move, choose) for move in (_asked_again, _turn_ends, _thread_wakes, _switch_is_driven)
      for choose in (_picks_cloud, _picks_local_then_cloud)],
])


@LATER_MOVES
@pytest.mark.asyncio
async def test_a_message_is_checked_whenever_the_switch_takes_it_along(on_local, move, choose):
    """While the source has a turn open its queue stays put, so the move can come after the choice."""
    _person_says("first")
    assert (await _by_tool())["status"] == "queued"
    _person_says("last")
    assert _rows(QUEUE) == [("first", LOCAL), (WORDS, LOCAL), ("last", LOCAL)]

    await move(choose)

    assert _rows(QUEUE) == [("first", CLOUD), ("last", CLOUD)]
    assert _rows(HELD) == [(WORDS, "held")]
    assert _asked() == [("Send T's reply to the T agent on Anthropic?", "Anthropic")]
    assert len(_rows(TOLD)) == 1
    [swap] = [event for event in on_local if event["type"] == "messages_replaced"]
    assert swap["removed_message_ids"] == ["send-1"]


@LATER_MOVES
@pytest.mark.asyncio
async def test_a_claimed_message_stays_whenever_the_switch_moves(on_local, move, choose):
    _person_says("first")
    await _by_tool()
    db = get_db()
    try:
        db.execute("UPDATE messages SET delivery_attempt_id='attempt' WHERE id='send-1'")
        db.commit()
    finally:
        db.close()

    await move(choose)

    assert _rows("SELECT content,target_model FROM messages WHERE id='send-1'") == [(WORDS, LOCAL)]
    assert _rows(HELD) == []


@pytest.mark.asyncio
async def test_a_source_that_can_run_reads_its_own_queue(on_local):
    """A first switch leaves these inputs on the local model, so nothing waits for the person."""
    _person_says("first")
    await _by_tool()

    await _picks_cloud()

    assert _rows(QUEUE) == [("first", LOCAL), (WORDS, LOCAL)]
    assert _rows(HELD) == []


@pytest.mark.parametrize("column,value", [
    ("write_started_at", "in-flight"), ("active_turn_id", "claimed"), ("write_outcome", "accepted"),
    ("seq", 400), ("delivery_attempt_id", "attempt"), ("delivery_state", "cancelled"),
])
@TURNS_TO_CLOUD
@pytest.mark.asyncio
async def test_a_message_a_turn_has_claimed_is_never_pulled_back(switching, change, column, value):
    await _by_tool()
    db = get_db()
    try:
        db.execute(f"UPDATE messages SET {column}=? WHERE id='send-1'", (value,))
        db.commit()
    finally:
        db.close()

    await change()

    assert _rows("SELECT content FROM messages WHERE id='send-1'") == [(WORDS,)]
    assert _rows(HELD) == []


@pytest.mark.asyncio
async def test_a_switch_replaced_by_another_local_model_holds_nothing(switching):
    await _by_tool()

    await _replaced_by(OTHER_LOCAL)()

    assert _rows(QUEUE) == [(WORDS, OTHER_LOCAL)]
    assert _rows(HELD) == []


@TURNS_TO_CLOUD
@pytest.mark.parametrize("ordinary", ["an ordinary sender", "a worker's result"])
@pytest.mark.asyncio
async def test_only_a_send_the_hold_covers_is_taken_back(switching, change, ordinary):
    """A worker's final result is never held, so a switch doesn't start holding it."""
    db = get_db()
    try:
        if ordinary == "an ordinary sender":
            db.execute("UPDATE threads SET local_only=0 WHERE id='sender'")
        else:
            accept_thread_input(
                "recipient", role="user", content=WORDS, intent="apply_now", message_id="result",
                metadata={"sender_kind": "agent", "from_thread": "sender", "completion": True}, db=db,
            )
        db.commit()
    finally:
        db.close()
    if ordinary == "an ordinary sender":
        await _by_tool()

    await change()

    assert _rows(QUEUE) == [(WORDS, CLOUD)]
    assert _rows(HELD) == []


@CASES
def test_the_hold_judges_the_model_admission_picks(switched, model, pending, status, held):  # noqa: F811
    """The two read the switch separately; this is what keeps them from parting."""
    switched(model, pending, status)
    _person_says("where does this go")
    db = get_db()
    try:
        thread = dict(db.execute("SELECT * FROM threads WHERE id='recipient'").fetchone())
    finally:
        db.close()

    assert _rows(QUEUE) == [("where does this go", next_input_model(thread))]
    assert (next_input_model(thread) == CLOUD) is held
