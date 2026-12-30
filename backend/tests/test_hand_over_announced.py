"""What a hand-over tells the app, and what is left when SQLite itself ends the write.

The attach runs inside the write that admits the message, so nothing of it is committed when the
plan write returns: its plan is announced, and a notice about an edit is shown, only after that.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3

import pytest

import infra.app_loop as app_loop
import infra.state as state
from delegation_fixtures import deleg_db  # noqa: F401
from infra.tool_result_errors import is_error_result
from plans import delegate_attach, service
from tests.rule_worker_helpers import world  # noqa: F401
from tests.test_asked_change_notice import edit, notices
from tests.test_hand_over_one_write import NEW_DONE, claude_code, native, start  # noqa: F401

pytestmark = pytest.mark.asyncio

SETTLE = 0.3  # long enough for work submitted to the application loop to run


@pytest.fixture
async def sent(monkeypatch, caplog):
    """Everything sent to the app from here on; a plan announced in an open write is a failure."""
    out: list[dict] = []
    monkeypatch.setattr(state, "broadcast_to_user", lambda _user, message, **_k: out.append(message))
    monkeypatch.setattr(state, "broadcast_to_thread", lambda _thread, message, **_k: out.append(message))
    app_loop.capture(asyncio.get_running_loop())
    yield out
    app_loop.clear()
    assert not [record for record in caplog.get_records("call") if "contract violation" in record.getMessage()]


async def listen(sent: list[dict]) -> None:
    """Let what the set-up announced go out, then forget it."""
    await asyncio.sleep(SETTLE)
    sent.clear()


def announced(sent: list[dict]) -> set[str]:
    return {plan["plan_id"] for message in sent if message.get("type") == "plans_changed" for plan in message["plans"]}


async def test_a_new_workers_hand_over_is_announced(start, sent):  # noqa: F811
    _whole, node_id = start.work("Estimate")
    plan_id = service._node_row(start.db, node_id)["plan_id"]
    await listen(sent)

    receipt = json.loads(await start.delegate(node_id))
    await asyncio.sleep(SETTLE)

    assert receipt["plan_task"]["attached"] is True
    assert plan_id in announced(sent)


@pytest.fixture
def helper(native):  # noqa: F811
    """A worker the caller already has."""
    native.db.execute(
        "INSERT INTO threads (id,user_id,project_id,model,title,spawned_by,created_at,updated_at) "
        "VALUES ('helper','u-test','proj-1','omlx@local/qwen','Helper',?,'t','t')", (native.caller,))
    native.db.commit()
    return "helper"


async def send(caller: str, worker: str, node_id: str):
    from tools.delegate_send import DelegateSendTool

    return await DelegateSendTool().execute(worker, "go on", _thread_id=caller, plan_node_id=node_id)


def edit_before_the_write(monkeypatch, start, whole: str, sent: list[dict]) -> None:  # noqa: F811
    """Change the piece of work once a later message is written and before it is sent, so a notice follows it."""
    from tools import delegate_send

    check = delegate_send.version_refusal

    async def edited(step, version):
        edit(start.db, whole, acceptance_criteria=NEW_DONE)
        await listen(sent)
        return await check(step, version)

    monkeypatch.setattr(delegate_send, "version_refusal", edited)


async def test_a_later_message_is_announced_and_its_correction_is_shown(native, helper, sent, monkeypatch):  # noqa: F811
    whole, node_id = native.work("Estimate")
    plan_id = service._node_row(native.db, node_id)["plan_id"]
    edit_before_the_write(monkeypatch, native, whole, sent)

    await send(native.caller, helper, node_id)
    await asyncio.sleep(SETTLE)

    (told,) = notices(native.db, helper)
    assert native.on(node_id) == helper
    assert plan_id in announced(sent)
    assert told["id"] in json.dumps(sent, default=str)


async def test_a_message_that_is_not_admitted_announces_nothing(native, helper, sent, monkeypatch):  # noqa: F811
    from infra import thread_driver
    from infra.send_types import SendRejected

    _whole, node_id = native.work("Estimate")
    await listen(sent)

    def refuse(*_args, **_kwargs):
        raise SendRejected(400, "not admitted")

    monkeypatch.setattr(thread_driver, "accept_thread_input", refuse)

    await send(native.caller, helper, node_id)
    await asyncio.sleep(SETTLE)

    assert native.on(node_id) is None
    assert announced(sent) == set()


@pytest.mark.parametrize("path", ["new worker", "later message"])
async def test_a_write_that_fails_to_commit_shows_and_wakes_nothing(native, helper, sent, monkeypatch, path):  # noqa: F811
    from infra import thread_execution
    from infra.db_connection import PooledConnection
    from plans.handed_message import HandedMessage

    whole, node_id = native.work("Estimate")
    edit_before_the_write(monkeypatch, native, whole, sent)
    await listen(sent)
    driven: list[str] = []

    async def drive(thread_id, *_args, **_kwargs):
        driven.append(thread_id)

    monkeypatch.setattr(thread_execution, "drive_thread", drive)
    attach, commit = HandedMessage._attach, PooledConnection.commit
    failing: list[PooledConnection] = []

    def uncommittable(self, db, worker):
        """Everything in the write works; then its own COMMIT fails, once."""
        failing.append(getattr(db, "_conn", db))
        return attach(self, db, worker)

    def full(connection):
        if connection in failing:
            failing.remove(connection)
            raise sqlite3.OperationalError("database or disk is full")
        commit(connection)

    monkeypatch.setattr(PooledConnection, "commit", full)
    monkeypatch.setattr(HandedMessage, "_attach", uncommittable)

    try:
        out = await (native.delegate(node_id) if path == "new worker" else send(native.caller, helper, node_id))
    except Exception as raised:  # noqa: BLE001 - either way the caller is told
        out = f"Error: {raised}"
    await asyncio.sleep(SETTLE)

    assert failing == [] and "database or disk is full" in str(out), out
    assert native.on(node_id) is None and native.held() == [node_id]
    assert announced(sent) == set() and "plan-wake:" not in json.dumps(sent, default=str)
    assert driven == []


async def test_a_disk_that_fills_during_the_attach_is_an_error_and_not_a_started_worker(start, monkeypatch):  # noqa: F811
    """A real SQLITE_FULL: SQLite rolls back the whole write, the first message included."""
    _whole, node_id = start.work("Estimate")
    hand_over = delegate_attach.hand_over
    ended: list[bool] = []

    def full(*args, db, **kwargs):
        with service._write(db):
            pages = db.execute("PRAGMA page_count").fetchone()[0]
            db.execute(f"PRAGMA max_page_count={pages}")
            try:
                db.execute("UPDATE threads SET title=hex(randomblob(4000000)) WHERE id=?", (start.caller,))
            finally:
                ended.append(not db.in_transaction)
                db.execute("PRAGMA max_page_count=1073741823")
            return hand_over(*args, db=db, **kwargs)

    monkeypatch.setattr(delegate_attach, "hand_over", full)

    try:
        error = await start.delegate(node_id)
    except Exception as raised:  # noqa: BLE001 - either way the caller is told
        error = f"Error: {raised}"

    assert ended == [True]
    assert is_error_result(error), error
    assert start.on(node_id) is None and start.held() == [node_id]
