"""A new worker's first message and its hold on the task commit together, on both real start paths.

So an edit made while the worker is being started is in the first thing it reads, and one made
after that reaches it as an ordinary change notice, behind that message. A start that fails
gives the task back to the caller.
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest

from delegation_fixtures import deleg_db  # noqa: F401
from infra.send_types import SendRejected, SendResult
from plans import admission, admission_attempts, delegation_replace, service
from tests.asked_helpers import DONE, piece, run
from tests.rule_worker_helpers import OWNER, world  # noqa: F401
from tests.test_asked_change_notice import edit, notices

pytestmark = pytest.mark.asyncio

NEW_DONE = "Both days, with the working shown."
CLOCK = re.compile(r"\[PASSIVE CONTEXT DIGEST\]\nCurrent time: [^\n]+")


class Start:
    """One start path: its caller, what runs between choosing the task and the first message, and what delivers it."""

    def __init__(self, db, caller: str, model: str) -> None:
        self.db, self.caller, self.model = db, caller, model
        self.before = lambda: None
        self.deliver_error: BaseException | None = None

    def work(self, title: str) -> tuple[str, str]:
        """The caller's current task: ``title`` of a run under one piece of work. The piece's id and the task's."""
        whole = piece(self.db, self.caller)
        _phase, steps = run(self.db, parent=whole, owner=self.caller)
        if service._node_row(self.db, steps[title])["state"] == "pending":
            service.transition_node(steps[title], "active", db=self.db)
        admission.start(
            steps[title], expected_revision=service.get_node(steps[title], db=self.db).revision,
            actor_id=self.caller, provenance="test", db=self.db,
        )
        self.db.commit()
        return whole.id, steps[title]

    async def delegate(self, node_id: str) -> str:
        from tools.delegate_task import DelegateTaskTool

        return await DelegateTaskTool().execute(
            task="do the work", model=self.model, _thread_id=self.caller, plan_node_id=node_id)

    def worker(self) -> str:
        (row,) = self.db.execute("SELECT id FROM threads WHERE spawned_by=?", (self.caller,)).fetchall()
        return str(row["id"])

    def queue(self, thread_id: str) -> list:
        """What a chat is given to read, in order, without the bare clock line every new chat opens with."""
        rows = self.db.execute(
            "SELECT id, content FROM messages WHERE thread_id=? AND input_order IS NOT NULL ORDER BY input_order",
            (thread_id,)).fetchall()
        return [row for row in rows if not CLOCK.fullmatch(row["content"])]

    def held(self) -> list[str]:
        return [str(row["node_id"]) for row in admission_attempts.current_for_executor(self.db, self.caller)]

    def on(self, node_id: str) -> str | None:
        return service._node_row(self.db, node_id)["spawned_thread_id"]


@pytest.fixture
def native(deleg_db, monkeypatch):  # noqa: F811
    """The native start: everything but the model turn is real."""
    from infra import send_service
    from tools import delegate_task

    deleg_db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('proj-1','P','t','t')")
    deleg_db.execute(
        "INSERT INTO threads (id,user_id,project_id,model,title,created_at,updated_at) "
        "VALUES ('parent-1','u-test','proj-1','omlx@local/qwen','Parent','t','t')")
    deleg_db.commit()
    start = Start(deleg_db, "parent-1", "omlx@local/qwen")
    create = delegate_task.create_visible_fresh_thread

    async def created(**kwargs):
        row = await create(**kwargs)
        start.before()
        return row

    async def delivered(*_args, **_kwargs):
        if start.deliver_error is not None:
            raise start.deliver_error
        return SendResult(driver="test")

    monkeypatch.setattr(delegate_task, "create_visible_fresh_thread", created)
    monkeypatch.setattr(delegate_task, "eligible_delegation_model", lambda m, **_scope: (m, None))
    monkeypatch.setattr(send_service, "_deliver_admission", delivered)
    return start


@pytest.fixture
def claude_code(world, monkeypatch):  # noqa: F811
    """The Claude Code start, with the stand-in process of ``rule_worker_helpers``."""
    from infra.database import get_db
    from subagents import cc_spawn

    start = Start(get_db(), OWNER, "claude-code/sonnet")
    process, deliver = cc_spawn._start_process, cc_spawn._deliver_initial_task

    async def started(prepared, *args):
        start.before()
        return await process(prepared, *args)

    async def delivered(*args):
        if start.deliver_error is not None:
            raise start.deliver_error
        return await deliver(*args)

    monkeypatch.setattr(cc_spawn, "_start_process", started)
    monkeypatch.setattr(cc_spawn, "_deliver_initial_task", delivered)
    return start


@pytest.fixture(params=["native", "claude_code"])
def start(request) -> Start:
    return request.getfixturevalue(request.param)


@pytest.mark.parametrize("title", ["Estimate", "Review"])
async def test_an_edit_while_the_worker_starts_is_in_the_first_thing_it_reads(start, title):
    whole, node_id = start.work(title)
    start.before = lambda: edit(start.db, whole, acceptance_criteria=NEW_DONE)

    receipt = json.loads(await start.delegate(node_id))

    assert receipt["plan_task"]["attached"] is True
    worker = receipt["thread_id"]
    first = start.queue(worker)[0]["content"]
    assert f"Done when: {NEW_DONE}" in first and DONE not in first
    assert "do the work" in first
    assert notices(start.db, worker) == []
    assert start.on(node_id) == worker
    assert start.held() == []  # the task left the caller's slot


async def test_an_edit_after_the_start_is_a_notice_behind_the_first_message(start):
    whole, node_id = start.work("Estimate")
    worker = json.loads(await start.delegate(node_id))["thread_id"]

    edit(start.db, whole, acceptance_criteria=NEW_DONE)

    queue = start.queue(worker)
    assert f"Done when: {DONE}" in queue[0]["content"]
    (told,) = notices(start.db, worker)
    assert told["id"] in [row["id"] for row in queue[1:]]


async def test_a_refused_hand_over_still_starts_the_worker_and_keeps_the_task(start, monkeypatch):
    from plans import delegate_attach

    _whole, node_id = start.work("Estimate")
    hand_over = delegate_attach.hand_over

    def partly(*args, **kwargs):
        with service._write(kwargs["db"]):
            hand_over(*args, **kwargs)
            raise service.PlanError("refused after a partial write")

    monkeypatch.setattr(delegate_attach, "hand_over", partly)

    receipt = json.loads(await start.delegate(node_id))

    assert receipt["plan_task"]["attached"] is False
    assert "refused after a partial write" in receipt["plan_task"]["note"]
    assert "do the work" in start.queue(receipt["thread_id"])[0]["content"]
    assert start.on(node_id) is None and start.held() == [node_id]


@pytest.mark.parametrize("title", ["Estimate", "Review"])
@pytest.mark.parametrize("how", ["fails", "is cancelled"])
async def test_a_start_that_ends_after_the_hand_over_gives_the_task_back(start, title, how):
    _whole, node_id = start.work(title)
    before = [row["id"] for row in start.queue(start.caller)]
    start.deliver_error = asyncio.CancelledError() if how == "is cancelled" else SendRejected(503, "no runtime")

    if how == "is cancelled":
        with pytest.raises(asyncio.CancelledError):
            await start.delegate(node_id)
    else:
        assert "no runtime" in await start.delegate(node_id)

    assert start.on(node_id) is None and start.held() == [node_id]
    assert service._node_row(start.db, node_id)["state"] == "active"
    assert [row["id"] for row in start.queue(start.caller)] == before  # told nothing beyond the error itself
    assert start.db.execute(
        "SELECT COUNT(*) FROM plan_nodes n JOIN plans p ON p.id=n.plan_id WHERE p.owner_id=? "
        "AND n.state IN ('pending','active')", (start.worker(),)).fetchone()[0] == 0


async def test_a_task_that_cannot_be_given_back_is_named_in_the_error_with_a_way_on_that_works(start, monkeypatch):
    from infra.tool_result_errors import is_error_result
    from plans import delegation, public
    from tools.handed_task import STILL_ATTACHED

    def broken(*_args, **_kwargs):
        raise RuntimeError("the write failed")

    _whole, node_id = start.work("Estimate")
    start.deliver_error = SendRejected(503, "no runtime")
    monkeypatch.setattr(public, "take_back_delegated_step", broken)

    error = await start.delegate(node_id)

    stuck = start.worker()
    assert "no runtime" in error and is_error_result(error)
    assert error.endswith(STILL_ATTACHED.format(node_id=node_id, worker=stuck))
    assert start.on(node_id) == stuck

    start.deliver_error = None
    other = json.loads(await start.delegate("none"))["thread_id"]
    delegation_replace.replace_spawned_thread(node_id, other, actor_id=start.caller, db=start.db)
    assert start.on(node_id) == other
    assert not delegation.has_open_structured_attachment(stuck, db=start.db)


async def test_a_start_held_for_a_restart_keeps_the_task_with_the_worker(start, monkeypatch):
    from infra import shutdown_claims

    _whole, node_id = start.work("Estimate")
    monkeypatch.setattr(shutdown_claims, "holds_new_turns", lambda **_kwargs: True)

    receipt = json.loads(await start.delegate(node_id))

    assert receipt["plan_task"]["attached"] is True
    assert start.on(node_id) == receipt["thread_id"] and start.held() == []
    assert "do the work" in start.queue(receipt["thread_id"])[0]["content"]


async def test_a_message_refused_at_admission_attaches_nothing(native, monkeypatch):
    from infra import thread_driver

    _whole, node_id = native.work("Estimate")

    def refuse(*_args, **_kwargs):
        raise SendRejected(400, "not admitted")

    monkeypatch.setattr(thread_driver, "accept_thread_input", refuse)

    assert "not admitted" in await native.delegate(node_id)
    assert native.on(node_id) is None and native.held() == [node_id]
