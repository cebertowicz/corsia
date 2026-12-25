"""#3658: a turn whose process is gone ends even when the lock refuses the save before its end.

A real write lock is held until the named save has been refused, so each case proves a
refusal happened. Before the fix that refusal stopped the settlement and the turn stayed
``running`` with nothing left to end it.
"""

import asyncio
import threading
from contextlib import asynccontextmanager

import pytest

from infra import lock_retry, write_admission
from infra.database import get_db, write_transaction
from test_cc_corsia_fault_rerun import driven  # noqa: F401
from test_cc_tool_failure_fence import _live_with_result_step, _tool_use
from test_cc_tool_result_echo_binding import _seed_thread

pytestmark = pytest.mark.usefixtures("signed_in_defaults", "driven")

COMPLETED_SAVE = "persist_completed_tool_results"
MISSING_SAVE = "persist_child_tool_result"


class _HeldLock:
    """The write lock, held by another thread until the save named ``until`` is refused."""

    def __init__(self):
        self.until, self.refused, self.writes = "", [], None
        self._held, self._release = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._hold, daemon=True)

    def _hold(self):
        db = get_db()
        try:
            with write_transaction(db, scope="another_writer"):
                self._held.set()
                self._release.wait(20)
                if self.writes is not None:
                    self.writes(db)
        finally:
            db.close()

    def take(self, until: str) -> None:
        self.until = until
        self._thread.start()
        assert self._held.wait(5)

    def note(self, message: str) -> None:
        self.refused.append(message.split(" waited")[0].split("for ")[-1])
        if self.refused[-1] == self.until:
            self._release.set()

    def free(self) -> None:
        self._release.set()
        if self._thread.ident:
            self._thread.join(5)


@pytest.fixture
def lock(monkeypatch):
    monkeypatch.setattr(write_admission, "WORKER_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(lock_retry, "FIRST_DELAY_S", 0.05)
    monkeypatch.setattr("infra.state.broadcast_to_thread", lambda *_: None)
    held, refuse = _HeldLock(), write_admission._synthetic_refusal

    def noted(message, errorname):
        held.note(message)
        return refuse(message, errorname)

    monkeypatch.setattr(write_admission, "_synthetic_refusal", noted)
    yield held
    held.free()


async def _ended(db, turn_id: str) -> str:
    """The turn's status once it stops running; ``running`` after 30 s, which only a stuck turn reaches."""
    for _ in range(3000):
        status = db.execute("SELECT status FROM active_turns WHERE id=?", (turn_id,)).fetchone()["status"]
        if status != "running":
            return status
        await asyncio.sleep(0.01)
    return "running"


def _tool_rows(db) -> list[str]:
    return [row["content"] for row in db.execute("SELECT content FROM messages WHERE role='tool' ORDER BY seq")]


def _taking_lock(run, lock, until: str):
    """``run``, with the lock taken once the tool has done its work and before its result is saved."""
    async def execute(name, arguments):
        result = await run(name, arguments)
        lock.take(until)
        return result
    return execute


@pytest.mark.asyncio
async def test_claude_code_turn_ends_and_keeps_the_result_it_could_not_save(isolated_db, monkeypatch, lock):
    from api import cc_attach
    from subagents.cc_runtime_state import _LIVE
    from tools.recorded_call import CompletedToolFailure

    db = get_db()
    identity = _seed_thread(db)
    live = await _live_with_result_step(db, identity, lambda *_: None, [])
    monkeypatch.setattr(
        live.tool_registry, "execute", _taking_lock(live.tool_registry.execute, lock, COMPLETED_SAVE),
    )
    try:
        with pytest.raises(CompletedToolFailure):
            await cc_attach._execute_admitted_tool(live, "thread-1", {
                "name": "read_file", "arguments": {"path": "file.txt"},
                "invocation_id": "invocation", "provider_tool_call_id": "call",
            })
        assert await _ended(db, identity.turn_id) == "error"
        assert COMPLETED_SAVE in lock.refused
        assert _tool_rows(db) == ["canonical completed result"]
    finally:
        lock.free()
        await asyncio.gather(live.session._terminal_driver, return_exceptions=True)
        await live.session.terminate()
        _LIVE.pop("thread-1", None)
        db.close()


@pytest.mark.asyncio
async def test_claude_code_turn_ends_when_its_missing_result_is_refused(isolated_db, monkeypatch, lock):
    """The reader's own write is refused, then the row that answers the open tool call."""
    from subagents.cc_runtime_events import _make_on_event
    from subagents.cc_runtime_state import _LIVE

    db = get_db()
    identity = _seed_thread(db)
    live = await _live_with_result_step(db, identity, lambda *_: None, [])
    session = live.session
    session._reader.cancel()
    await asyncio.gather(session._reader, return_exceptions=True)
    session._on_event = _make_on_event(live, "thread-1", lambda *_: None, None)

    async def read_raw():
        lock.take(MISSING_SAVE)
        return False, {"type": "assistant", "message": {
            "id": "msg-2", "role": "assistant", "content": [{"type": "text", "text": "more work"}],
        }}

    async def read_stderr():
        return ""

    monkeypatch.setattr(session, "_read_raw_event", read_raw)
    monkeypatch.setattr(session, "_read_stderr", read_stderr)
    session._reader = asyncio.create_task(session._read_loop())
    try:
        assert await _ended(db, identity.turn_id) == "error"
        assert MISSING_SAVE in lock.refused
        assert len(_tool_rows(db)) == 1
    finally:
        lock.free()
        await session.terminate()
        await asyncio.gather(session._reader, return_exceptions=True)
        _LIVE.pop("thread-1", None)
        db.close()


@asynccontextmanager
async def _codex(db, identity, registry=None):
    """A live Codex session with one open ``edit`` call, ended through the real exit path."""
    from subagents import codex_runtime
    from subagents import codex_turn_settlement
    from subagents.child_thread import persist_assistant_step
    from subagents.codex_app_server import CodexAppServerSession
    from subagents.codex_runtime_state import _LIVE, _LiveCodex
    from tests.test_codex_tool_control_lifecycle import Process

    step = persist_assistant_step("thread-1", content="", tool_uses=[{
        "id": "call-turn", "name": "edit", "arguments": {}}], turn_id=identity.turn_id, db=db)
    db.commit()
    session = CodexAppServerSession(
        binary="unused", task=None, codex_thread_id="provider", corsia_thread_id="thread-1",
        corsia_turn_identity=identity, tool_registry=registry)
    session._proc = Process()
    session._track_active_turn("turn")
    live = _LiveCodex(session=session, parent_thread_id=None, name="test", codex_thread_id="provider",
                      corsia_turn=identity, catalog_model_id="codex/gpt-5.4")
    live.bind_app_server_session(session)
    live.tool_step_ids["call-turn"] = step
    live.tool_names["call-turn"] = "edit"
    live.tools_settled.clear()
    _LIVE.put("thread-1", live)

    async def exited(code, stderr):
        await codex_turn_settlement._finish_transport_exit("thread-1", live, session, code, stderr, lambda *_: None)

    session._on_exit = exited
    try:
        yield session
    finally:
        await session.terminate(timeout=0.2)
        await asyncio.gather(session._reader, return_exceptions=True)
        _LIVE.pop("thread-1", None)
        db.close()


@pytest.mark.asyncio
async def test_codex_turn_ends_and_keeps_the_result_it_could_not_save(isolated_db, monkeypatch, lock):
    from subagents.codex_tool_requests import ToolRequests
    from tests.plan_execution_helpers import ProbeTool, registry_of
    from tests.test_codex_tool_control_lifecycle import tool_call

    async def usage(*_args):
        counts = {"inputTokens": 100, "outputTokens": 10}
        return {"last": counts, "total": counts}

    monkeypatch.setattr(ToolRequests, "_usage", usage)
    db = get_db()
    identity = _seed_thread(db)
    registry = registry_of(ProbeTool("edit", result="completed Codex effect"))
    monkeypatch.setattr(registry, "execute", _taking_lock(registry.execute, lock, COMPLETED_SAVE))
    async with _codex(db, identity, registry) as session:
        session._reader = asyncio.create_task(session._read_loop())
        session._proc.send(tool_call())
        status = await _ended(db, identity.turn_id)
        lock.free()
        assert status == "error"
        assert COMPLETED_SAVE in lock.refused
        assert _tool_rows(db) == ["completed Codex effect"]


@pytest.mark.asyncio
async def test_codex_turn_ends_when_its_missing_result_is_refused(isolated_db, monkeypatch, lock):
    from infra.db_async import run_in_db
    from subagents.child_thread import persist_assistant_step

    db = get_db()
    identity = _seed_thread(db)

    async def handle(_message):
        lock.take(MISSING_SAVE)
        await run_in_db(lambda: persist_assistant_step(
            "thread-1", content="more", tool_uses=[], turn_id=identity.turn_id))

    async with _codex(db, identity) as session:
        monkeypatch.setattr(session, "_handle_message", handle)
        session._reader = asyncio.create_task(session._read_loop())
        session._proc.send({"method": "item/completed", "params": {}})
        status = await _ended(db, identity.turn_id)
        lock.free()
        assert status == "error"
        assert MISSING_SAVE in lock.refused
        assert len(_tool_rows(db)) == 1


def _real_result(turn_id: str, step_id: str, call_id: str, name: str, arguments: dict):
    """A write that saves the call's real result, as the tool bridge does."""
    from core.tool_result_delivery import persist_tool_execution_result

    return lambda db: persist_tool_execution_result(
        thread_id="thread-1", turn_id=turn_id, invocation_id="late", assistant_step_id=step_id,
        provider_tool_call_id=call_id, name=name, arguments=arguments, content="real result",
        is_error=False, db=db)


@asynccontextmanager
async def _claude(db, identity):
    """A live Claude Code session with one open call, its reader stopped and its events off the loop."""
    from subagents.cc_runtime_events import _make_on_event
    from subagents.cc_runtime_state import _LIVE

    live = await _live_with_result_step(db, identity, lambda *_: None, [])
    live.session._reader.cancel()
    await asyncio.gather(live.session._reader, return_exceptions=True)
    live.session._on_event = _make_on_event(live, "thread-1", lambda *_: None, None)
    try:
        yield live
    finally:
        await live.session.terminate()
        _LIVE.pop("thread-1", None)
        db.close()


@pytest.mark.asyncio
async def test_claude_code_real_result_saved_during_the_wait_gets_no_stand_in(isolated_db, lock):
    from subagents.cc_event_tool_settlement import settle_missing_tool_results

    db, frames = get_db(), []
    identity = _seed_thread(db)
    async with _claude(db, identity) as live:
        lock.writes = _real_result(
            identity.turn_id, live.tool_step_ids["call"], "call", "read_file", {"path": "file.txt"})
        lock.take(MISSING_SAVE)
        await settle_missing_tool_results(
            live=live, child_id="thread-1", identity=identity,
            bcast=lambda _thread, frame: frames.append(frame), db=None, ends_turn=True)
        assert MISSING_SAVE in lock.refused
        assert _tool_rows(db) == ["real result"]
        assert [frame["type"] for frame in frames] == ["step_text"]
        assert not live.tool_step_ids and live.tools_settled.is_set()


@pytest.mark.asyncio
async def test_codex_real_result_saved_during_the_wait_gets_no_stand_in(isolated_db, lock):
    from subagents.codex_runtime_events import settle_missing_tool_results
    from subagents.codex_runtime_state import _LIVE

    db, frames = get_db(), []
    identity = _seed_thread(db)
    async with _codex(db, identity) as session:
        session._reader = asyncio.create_task(asyncio.sleep(0))
        live = _LIVE.get("thread-1")
        lock.writes = _real_result(identity.turn_id, live.tool_step_ids["call-turn"], "call-turn", "edit", {})
        lock.take(MISSING_SAVE)
        await settle_missing_tool_results(
            live=live, thread_id="thread-1", identity=identity,
            bcast=lambda _thread, frame: frames.append(frame))
        assert MISSING_SAVE in lock.refused
        assert _tool_rows(db) == ["real result"]
        assert [frame["type"] for frame in frames] == ["step_text"]
        assert not live.tool_step_ids and live.tools_settled.is_set()


async def _stop(live, _identity):
    from subagents.cc_handle_close import close_and_finalize

    assert await close_and_finalize("thread-1", live, lambda *_: None) is True


async def _preempt(live, identity):
    from subagents.cc_preempt import _settle_preempted_turn

    assert await _settle_preempted_turn("thread-1", live, identity, sent=True, bcast=lambda *_: None, db=None)


async def _result(live, _identity):
    await live.session._on_event({"kind": "result", "subtype": "success", "result": "done", "is_error": False})


@pytest.mark.asyncio
@pytest.mark.parametrize("end, status", [(_stop, "cancelled"), (_preempt, "completed"), (_result, "completed")])
async def test_claude_code_turn_ends_on_every_other_path(isolated_db, lock, end, status):
    """Stop, a newer message and the turn's own result each wait out the lock, then end the turn."""
    db = get_db()
    identity = _seed_thread(db)
    async with _claude(db, identity) as live:
        lock.take(MISSING_SAVE)
        await end(live, identity)
        assert lock.refused == [MISSING_SAVE]
        assert await _ended(db, identity.turn_id) == status
        assert len(_tool_rows(db)) == 1


@pytest.mark.asyncio
async def test_live_turn_tries_a_refused_stand_in_once(isolated_db, monkeypatch, lock):
    """A step that lands after an interrupt holds the event lock a Stop needs, so it never waits."""
    from infra.database import is_lock_refusal
    from subagents import cc_event_steps

    db = get_db()
    identity = _seed_thread(db)
    settle = cc_event_steps.settle_missing_tool_results

    async def settle_under_lock(**kwargs):
        lock.take(MISSING_SAVE)
        await settle(**kwargs)

    monkeypatch.setattr(cc_event_steps, "settle_missing_tool_results", settle_under_lock)
    async with _claude(db, identity) as live:
        live.interrupt_requested = True
        with pytest.raises(Exception) as refused:
            await live.session._on_event(_tool_use("call-2", "other.txt"))
        assert is_lock_refusal(refused.value)
        assert lock.refused == [MISSING_SAVE]
        assert not live.event_lock.locked()
