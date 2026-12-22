"""The two pending-epoch lookups skip a chat's replies and tool rows.

Replacing a switch and returning a failed one both find rows by their pending
epoch under the write lock. Only inputs carry an epoch, and every input has an
``input_order``, so both say so and search the input-order index. They do not
use the switch point (``switch_after_input_order``) as the bound: it can move
up past an input that is still in the pending epoch.
"""

from __future__ import annotations

import pytest

from infra.database import get_db
from infra.input_admission import accept_thread_input
from infra.model_switches import fail_switch, request_switch
from infra.queued_input_settlement import cancel_queued_input

THREAD = "switch-thread"
SOURCE = "local/source"
FIRST = "native/first"
SECOND = "native/second"
INPUT_ORDER_PLAN = [
    "SEARCH messages USING INDEX idx_messages_input_order (thread_id=? AND input_order>?)"
]


@pytest.fixture
def switching(isolated_db):
    """A chat with an answered input and its replies, preparing a switch to FIRST."""
    db = get_db()
    for model in (SOURCE, FIRST, SECOND):
        db.execute(
            "INSERT INTO models (id,provider,provider_model_id,litellm_model,"
            "display_name,context_window,created_at,updated_at) "
            "VALUES (?,'local',?,?,?,200000,'t0','t0')", (model,) * 4,
        )
    db.execute(
        "INSERT INTO threads (id,user_id,model,created_at,updated_at) "
        "VALUES (?,'user-1',?,'t0','t0')", (THREAD, SOURCE),
    )
    db.commit()
    _accept(db, 1)
    db.execute("UPDATE messages SET delivery_state='delivered',seq=1 WHERE id='input-1'")
    for seq, role in ((2, "assistant"), (3, "tool"), (4, "assistant")):
        db.execute(
            "INSERT INTO messages (id,thread_id,role,content,created_at,delivery_state,seq) "
            "VALUES (?,?,?,'reply','t0','delivered',?)", (f"reply-{seq}", THREAD, role, seq),
        )
    db.execute("UPDATE threads SET next_message_seq=5 WHERE id=?", (THREAD,))
    db.commit()
    _switch(db, FIRST, "switch-1")
    try:
        yield db
    finally:
        db.close()


def _accept(db, order):
    accept_thread_input(
        THREAD, role="user", content=f"input {order}", intent="apply_now",
        message_id=f"input-{order}", db=db,
    )


def _switch(db, destination, operation):
    return request_switch(THREAD, destination, operation_id=operation, requested_at="t1", db=db)


def _fail(db, operation):
    fail_switch(operation, error="cold checkpoint does not fit", db=db)


def _targets(db):
    """Every input after the first: its epoch, model and delivery revision."""
    return {
        row["id"]: (row["target_execution_epoch"], row["target_model"], row["delivery_revision"])
        for row in db.execute(
            "SELECT id,target_execution_epoch,target_model,delivery_revision FROM messages "
            "WHERE input_order>1",
        )
    }


def _switch_point(db):
    return db.execute("SELECT switch_after_input_order FROM threads WHERE id=?", (THREAD,)).fetchone()[0]


@pytest.mark.parametrize(("call", "lookup"), (
    (lambda db: _switch(db, SECOND, "switch-2"), "UPDATE messages SET target_model="),
    (lambda db: _fail(db, "switch-1"), "SELECT id,seq,active_turn_id,"),
), ids=("replace", "return"))
def test_pending_epoch_lookups_skip_replies_without_planner_stats(switching, call, lookup):
    """The plan comes from the statement each real function ran, with no sort step."""
    _accept(switching, 2)
    assert switching.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE name='sqlite_stat1'",
    ).fetchone()[0] == 0
    ran: list[str] = []
    switching.set_trace_callback(ran.append)
    try:
        call(switching)
    finally:
        switching.set_trace_callback(None)

    (sql,) = [
        statement for statement in ran
        if statement.startswith(lookup) and "WHERE thread_id=" in statement
        and "target_execution_epoch=1" in statement
    ]
    assert [row[3] for row in switching.execute("EXPLAIN QUERY PLAN " + sql)] == INPUT_ORDER_PLAN


def test_replacing_twice_moves_every_waiting_input_each_time(switching):
    _accept(switching, 2)
    _accept(switching, 3)

    second = _switch(switching, SECOND, "switch-2")
    assert set(second.updated_input_ids) == {"input-2", "input-3"}
    assert _targets(switching) == {"input-2": (1, SECOND, 2), "input-3": (1, SECOND, 2)}

    third = _switch(switching, FIRST, "switch-3")
    assert set(third.updated_input_ids) == {"input-2", "input-3"}
    assert _targets(switching) == {"input-2": (1, FIRST, 3), "input-3": (1, FIRST, 3)}


def test_replacing_a_failed_switch_moves_only_what_the_return_left(switching):
    """The return stops at the started input; the replacement then retargets the rest."""
    for order in (2, 3, 4):
        _accept(switching, order)
    switching.execute("UPDATE messages SET write_started_at='t2' WHERE id='input-3'")
    switching.commit()
    _fail(switching, "switch-1")

    replaced = _switch(switching, SECOND, "switch-2")

    assert set(replaced.updated_input_ids) == {"input-3", "input-4"}
    assert _targets(switching) == {
        "input-2": (0, SOURCE, 2), "input-3": (1, SECOND, 2), "input-4": (1, SECOND, 2),
    }


@pytest.mark.parametrize("started", (
    "write_started_at='t2'",
    "delivery_state='delivered',seq=5",
), ids=("writing", "delivered"))
def test_the_return_stops_at_a_started_input_in_the_middle(switching, started):
    for order in (2, 3, 4):
        _accept(switching, order)
    switching.execute(f"UPDATE messages SET {started} WHERE id='input-3'")
    switching.commit()

    _fail(switching, "switch-1")

    assert _targets(switching) == {
        "input-2": (0, SOURCE, 2), "input-3": (1, FIRST, 1), "input-4": (1, FIRST, 1),
    }


def test_a_raised_switch_point_does_not_hide_a_cancelled_input(switching, monkeypatch):
    """Why the switch point is not the bound: here it passes an input still in the epoch."""
    _accept(switching, 2)
    cancel_queued_input(THREAD, "input-2", revision=1, db=switching)
    cancelled_revision = _targets(switching)["input-2"][2]
    _fail(switching, "switch-1")
    _accept(switching, 3)
    assert _targets(switching)["input-3"] == (0, SOURCE, 1)
    assert _switch_point(switching) == 1

    # The source's account is at its limit, so the waiting input moves too.
    monkeypatch.setattr("infra.held_admission.limited_admission", lambda *_args, **_kwargs: object())
    _switch(switching, SECOND, "switch-2")
    assert _switch_point(switching) == 2

    third = _switch(switching, FIRST, "switch-3")

    assert set(third.updated_input_ids) == {"input-2", "input-3"}
    assert _targets(switching) == {
        "input-2": (1, FIRST, cancelled_revision + 2), "input-3": (1, FIRST, 3),
    }
