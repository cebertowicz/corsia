"""A hand-over whose Turn waits, fails or can't take all of its input still ends on what was asked.

The message and the correction behind it are two inputs. Whatever happens to the Turn that would
have read them, the worker is given what was asked in the end, and the sender's receipt names the
message it sent.
"""

from __future__ import annotations

from dataclasses import replace
import json
import sqlite3
from types import SimpleNamespace

import pytest

from delegation_fixtures import deleg_db  # noqa: F401
from infra.database import write_transaction
from infra.model_switch_inputs import adopt_first_model
from infra.thread_driver import finish_turn
from infra.thread_inputs import start_idle_turn
from plans import mutations, service
from plans.delegate_attach import choose_for_send
from tests.asked_helpers import DONE, GOAL, PUBLIC, STEPS, piece, run, task
from tests.child_parent_notice_helpers import db
from tests.review_settle_helpers import AUTHOR, act, harvest, submit, thread
from tests.test_asked_change_notice import LONG, NEW_GOAL, edit, shop
from tests.test_asked_message_order import goals, held_message, read, read_in
from tests.test_asked_outdated_hand_over import sent, written
from tests.test_hand_over_one_write import native  # noqa: F401
from tools.handed_task import with_task_line

__all__ = ["db"]

NEW_DONE = "Both days, with the working shown."


def fail_start(db, turn_id: str = "turn-1") -> None:
    """The Turn ends before anything of it is written, and takes its input with it."""
    finish_turn(turn_id, outcome="error", ended_at="t", successor_turn_id=f"{turn_id}-next", boot_epoch="boot",
                error="the model did not start", db=db)
    db.commit()


def test_a_worker_with_no_model_yet_starts_with_both_once_it_has_one(db):
    step, text = held_message(db)
    thread(db, "helper")
    db.execute("UPDATE threads SET model=NULL WHERE id='helper'")
    db.commit()

    _handed, admission = sent(db, step, text)
    assert admission.batch is None
    with write_transaction(db, scope="pick") as connection:
        adopt_first_model(connection, "helper", "native/model", now="t")
    assert start_idle_turn("helper", turn_id="turn-2", boot_epoch="boot", started_at="t", db=db) is not None

    assert goals(read_in(db, "turn-2")) == ["old", "new"]


@pytest.mark.parametrize("title", ["Estimate", "Review"])
@pytest.mark.parametrize("edited", [False, True])
def test_after_a_failed_start_the_next_message_says_what_was_asked(db, edited, title):
    if edited:
        step, text = held_message(db, title)
    else:
        _whole, _phase, steps = shop(db)
        step, text = written(db, steps[title])
    sent(db, step, text, version="v1" if title == "Review" else None)
    fail_start(db)

    again = choose_for_send(AUTHOR, "helper", step.node_id, db=db)

    assert again.already_attached
    assert goals([with_task_line("Please try again.", again, AUTHOR)]) == ["new" if edited else "old"]


@pytest.mark.parametrize("title", ["Estimate", "Review"])
def test_a_message_that_reached_the_worker_or_still_waits_is_not_said_again(db, title):
    _whole, _phase, steps = shop(db)
    step, text = written(db, steps[title])
    sent(db, step, text, version="v1" if title == "Review" else None)

    for state in ("queued", "delivered"):
        db.execute("UPDATE messages SET delivery_state=? WHERE id='the-message'", (state,))
        again = choose_for_send(AUTHOR, "helper", step.node_id, db=db)
        assert (again.already_attached, again.brief, again.task_line) == (True, None, None)


def next_message(db, node_id: str) -> list[str]:
    """Which goal the sender's next message to the helper about this task says."""
    again = choose_for_send(AUTHOR, "helper", node_id, db=db)
    assert again.already_attached
    return goals([with_task_line("Please go on.", again, AUTHOR)])


def handed(db):
    """The piece and the step, whose helper has read the message handing it over."""
    whole, _phase, steps = shop(db)
    step, text = written(db, steps["Estimate"])
    sent(db, step, text)
    read(db, "helper")
    return whole, step.node_id


def next_turn(db, start: str, turn_id: str = "turn-2") -> None:
    """The helper's next Turn takes its waiting input, which is then read, or lost with a failed start."""
    assert start_idle_turn("helper", turn_id=turn_id, boot_epoch="boot", started_at="t", db=db) is not None
    if start == "read":
        read(db, "helper")
    else:
        fail_start(db, turn_id)


@pytest.mark.parametrize(("start", "said"), [("read", []), ("failed", ["old"])])
def test_after_work_is_sent_back_the_next_message_says_what_that_start_lost(db, start, said):
    whole, node_id = handed(db)
    submit(db, "helper")
    harvest(db)
    result = act(db, whole.plan_id, "reject", node_id, feedback="Again.")
    assert isinstance(result, dict), result
    db.commit()
    (revision,) = db.execute(
        "SELECT id FROM plan_nodes WHERE spawned_thread_id='helper' AND follow_up_of=?", (node_id,)).fetchone()

    next_turn(db, start)

    assert next_message(db, revision) == said


@pytest.mark.parametrize("edited", [False, True])
def test_a_task_back_from_another_worker_is_said_again_only_if_it_changed(db, edited):
    whole, node_id = handed(db)
    thread(db, "second")
    mutations.replace_spawned_thread(node_id, "second", actor_id=AUTHOR, db=db)
    if edited:
        edit(db, whole.id, intent=NEW_GOAL)
    mutations.replace_spawned_thread(node_id, "helper", actor_id=AUTHOR, db=db)
    db.commit()

    assert next_message(db, node_id) == (["new"] if edited else [])


@pytest.mark.parametrize(("start", "said"), [("still waits", []), ("read", []), ("failed", ["new"])])
def test_an_edit_whose_notice_was_lost_is_in_the_next_message(db, start, said):
    whole, node_id = handed(db)
    edit(db, whole.id, intent=NEW_GOAL)
    db.commit()
    if start != "still waits":
        next_turn(db, start)

    assert next_message(db, node_id) == said


@pytest.mark.parametrize(("start", "said"), [("still waits", False), ("read", False), ("failed", True)])
def test_a_list_too_long_to_send_is_named_again_when_its_notice_was_lost(db, start, said):
    whole, _phase, steps = shop(db)
    edit(db, whole.id, acceptance_criteria=LONG)
    step, text = written(db, steps["Estimate"])
    assert "too long to include here" in text
    sent(db, step, text)
    read(db, "helper")
    edit(db, whole.id, acceptance_criteria=LONG + "Then once more.")
    if start != "still waits":
        next_turn(db, start)

    again = choose_for_send(AUTHOR, "helper", step.node_id, db=db)

    assert (again.task_line is not None) == said


@pytest.mark.parametrize("start", [None, "read", "failed"])
def test_a_list_too_long_to_send_is_not_named_in_every_later_message(db, start):
    """What was edited before a message is in what that message sends the worker to read."""
    whole, _phase, steps = shop(db)
    edit(db, whole.id, acceptance_criteria=LONG)
    step, text = written(db, steps["Estimate"])
    sent(db, step, text)
    read(db, "helper")
    if start is not None:
        edit(db, whole.id, acceptance_criteria=LONG + "Then once more.")
        next_turn(db, start)

    said = []
    for name in ("second", "third", "fourth"):
        again = choose_for_send(AUTHOR, "helper", step.node_id, db=db)
        said.append(again.task_line is not None)
        sent(db, again, with_task_line("Go on.", again, AUTHOR), message_id=name, turn_id=f"turn-{name}")
        read(db, "helper")

    assert said == [start == "failed", False, False]


@pytest.mark.parametrize("start", ["read", "failed"])
def test_a_public_reviewers_edited_check_is_in_its_next_message_once(db, start):
    _whole, _phase, steps = shop(db, PUBLIC)
    step, text = written(db, steps["Review"])
    sent(db, step, text, version="v1")
    read(db, "helper")
    edit(db, step.node_id, acceptance_criteria=NEW_DONE)
    next_turn(db, start)

    again = choose_for_send(AUTHOR, "helper", step.node_id, db=db)
    assert NEW_DONE in again.brief
    assert goals([again.brief]) == []

    sent(db, again, with_task_line("Go on.", again, AUTHOR), version="v1", message_id="next", turn_id="turn-next")
    read(db, "helper")
    assert choose_for_send(AUTHOR, "helper", step.node_id, db=db).brief is None


@pytest.mark.parametrize("told_by", ["a notice", "the next message"])
@pytest.mark.parametrize("edited", ["the piece", "the task its goal comes from", "a reviewer's check", "a public one's"])
def test_words_changed_and_changed_back_are_said_again_if_the_last_notice_was_lost(db, edited, told_by):
    """The worker's first message holds the words of today, and what it read after them was different."""
    source = task(db, title="Weekend plan", intent=GOAL)
    if edited == "the task its goal comes from":
        plan = service.ensure_plan("thread", AUTHOR, db=db)
        whole = service.add_node(
            plan.id, kind="phase", title="Sunday opening", acceptance_criteria=DONE, intent_node_id=source, db=db)
        _phase, steps = run(db, parent=whole)
    else:
        whole, _phase, steps = shop(db, PUBLIC if edited == "a public one's" else None)
    node_id, field, first, other = {
        "the piece": (whole.id, "intent", GOAL, NEW_GOAL),
        "the task its goal comes from": (source, "intent", GOAL, NEW_GOAL),
    }.get(edited, (steps["Review"], "acceptance_criteria", STEPS[1]["check"], NEW_DONE))
    step, text = written(db, steps["Review" if field == "acceptance_criteria" else "Estimate"])
    assert first in text
    version = "v1" if edited == "a public one's" else None
    sent(db, step, text, version=version)
    read(db, "helper")

    edit(db, node_id, **{field: other})
    next_turn(db, "read" if told_by == "a notice" else "failed", "turn-2")
    if told_by == "the next message":
        step = choose_for_send(AUTHOR, "helper", step.node_id, db=db)
        text = with_task_line("Go on.", step, AUTHOR)
        assert other in text
        sent(db, step, text, version=version, message_id="next", turn_id="turn-next")
        read(db, "helper")
    edit(db, node_id, **{field: first})
    next_turn(db, "failed", "turn-3")

    again = choose_for_send(AUTHOR, "helper", step.node_id, db=db)
    assert first in with_task_line("Go on.", again, AUTHOR)


@pytest.mark.parametrize("told_before", [False, True])
def test_work_moved_under_another_goal_is_said_in_the_next_message(db, told_before):
    whole, phase, steps = shop(db)
    step, text = written(db, steps["Estimate"])
    sent(db, step, text)
    read(db, "helper")
    if told_before:
        edit(db, whole.id, acceptance_criteria=NEW_DONE)
        next_turn(db, "read")
    edit(db, phase.id, parent_id=piece(db, title="Another piece", goal=NEW_GOAL).id)

    assert next_message(db, step.node_id) == ["new"]


def test_a_message_that_could_not_say_what_was_asked_is_followed_by_one_that_does(db):
    _whole, _phase, steps = shop(db)
    step, _text = written(db, steps["Estimate"])
    sent(db, step, with_task_line("Go.", replace(step, task_line=None), AUTHOR))
    read(db, "helper")

    assert next_message(db, step.node_id) == ["old"]


def test_what_was_asked_is_not_said_again_after_a_message_that_only_names_the_task(db):
    _whole, _phase, steps = shop(db, PUBLIC)
    step, text = written(db, steps["Review"])
    sent(db, step, text, version="v1")
    read(db, "helper")
    for message_id in ("second", "third"):
        again = choose_for_send(AUTHOR, "helper", step.node_id, db=db)
        assert (again.brief, again.task_line) == (None, None)
        text = with_task_line("Go on.", again, AUTHOR)
        sent(db, again, text, version="v1", message_id=message_id, turn_id=f"turn-{message_id}")
        read(db, "helper")


@pytest.fixture
def helper(native):  # noqa: F811
    """A helper the caller already started, and the caller's task to hand it: the start, the piece and the task."""
    whole, node_id = native.work("Estimate")
    native.db.execute(
        "INSERT INTO threads (id,user_id,project_id,model,title,spawned_by,created_at,updated_at) "
        "VALUES ('helper','u-test','proj-1','omlx@local/qwen','Helper','parent-1','t','t')")
    native.db.commit()
    return native, whole, node_id


async def send(node_id: str) -> dict:
    from tools.delegate_send import DelegateSendTool

    return json.loads(await DelegateSendTool().execute(
        "helper", "go on", _thread_id="parent-1", plan_node_id=node_id, idempotency_key="my-message"))


@pytest.mark.asyncio
@pytest.mark.parametrize("edited", ["after the failed start", "not at all"])
async def test_a_retry_of_the_failed_message_is_corrected_too(helper, edited):
    from api.thread_inbox_actions import retry_thread_delivery_now

    start, whole, node_id = helper
    await send(node_id)
    (turn,) = start.db.execute("SELECT active_turn_id FROM messages WHERE id='my-message'").fetchone()
    fail_start(start.db, turn)
    if edited != "not at all":
        edit(start.db, whole, acceptance_criteria=NEW_DONE)
        start.db.execute("UPDATE messages SET delivery_state='delivered' WHERE thread_id='helper' AND id LIKE 'plan-wake:%'")
        start.db.execute("UPDATE active_turns SET status='completed' WHERE thread_id='helper'")
        start.db.commit()

    await retry_thread_delivery_now("helper", "my-message", "u-test")

    (copy_turn,) = start.db.execute("SELECT id FROM active_turns WHERE thread_id='helper' AND status='running'").fetchone()
    said = [name for text in read_in(start.db, copy_turn)
            for name, words in (("old", DONE), ("new", NEW_DONE)) if words in text]
    assert said == (["old"] if edited == "not at all" else ["old", "new"])


@pytest.mark.asyncio
async def test_a_retry_that_could_not_be_written_is_an_error(helper, monkeypatch):
    from api.thread_inbox_actions import retry_thread_delivery_now
    from plans.handed_message import RepeatedMessage

    start, _whole, node_id = helper
    await send(node_id)
    (turn,) = start.db.execute("SELECT active_turn_id FROM messages WHERE id='my-message'").fetchone()
    fail_start(start.db, turn)

    def broken(*_args):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(RepeatedMessage, "_attach", broken)
    with pytest.raises(sqlite3.OperationalError):
        await retry_thread_delivery_now("helper", "my-message", "u-test")


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", ["fits both", "fits the message alone", "has no model to run"])
async def test_the_receipt_names_the_message_that_was_sent(helper, monkeypatch, turn):
    """Its correction is queued behind it, so the last input of the Turn is not the one the sender sent."""
    import infra.input_render as input_render
    import infra.send_service as send_service
    import infra.thread_execution as execution
    import infra.unavailable_model_recovery as recovery
    from tools import delegate_send

    start, whole, node_id = helper
    monkeypatch.setattr(send_service, "_deliver_admission", DELIVER)
    asked = delegate_send.version_refusal

    async def edited_meanwhile(step, version):
        edit(start.db, whole, acceptance_criteria=NEW_DONE)
        start.db.commit()
        return await asked(step, version)

    async def prepared(batch, **_kwargs):
        over = turn == "fits the message alone" and len(batch.items) > 1 and batch.items[-1].message_id != "my-message"
        ledger = SimpleNamespace(rendered_input_tokens=2 if over else 1, effective_window_tokens=1)
        return SimpleNamespace(prepared_context=SimpleNamespace(fit_ledger=ledger), batch=None)

    async def target(*_args, **_kwargs):
        return SimpleNamespace(catalog_id="omlx@local/qwen", availability_reason="model_unavailable")

    ran: list[str] = []

    async def dispatched(batch, _dispatcher, **_kwargs):
        ran.extend(item.message_id for item in batch.items if not item.message_id.startswith("context-digest:"))
        return "turn_engine", None, batch.identity

    monkeypatch.setattr(delegate_send, "version_refusal", edited_meanwhile)
    monkeypatch.setattr(input_render, "prepare_claimed_batch", prepared)
    monkeypatch.setattr(send_service, "_target_for", target)
    monkeypatch.setattr(recovery, "classify_target_admission", lambda _t: "wait" if "no model" in turn else "run")
    monkeypatch.setattr(execution, "dispatch_fenced_batch", dispatched)

    receipt = await send(node_id)

    if turn == "has no model to run":
        assert (receipt["queued"]["message_id"], ran) == ("my-message", [])
        return
    assert receipt.get("status") != "queued"
    assert ran[0] == "my-message"
    assert [name.startswith("plan-wake:") for name in ran[1:]] == ([True] if turn == "fits both" else [])


def _deliver():
    import infra.send_service as send_service

    return send_service._deliver_admission


#: The real one, kept before the ``native`` fixture puts a stand-in there.
DELIVER = _deliver()
