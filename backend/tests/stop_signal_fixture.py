"""A real backend with work open, run by test_stop_signal (never installed).

argv[1] names what is open when the test signals it. The backend, its lifespan, routes and
Stop are real. Only the provider process and the tool itself are stand-ins.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import os
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
from typing import Any

THREAD, WORKER, TOKEN, MODEL = "open-thread", "open-worker", "test-token", "claude-code/sonnet"


def say(word: str) -> None:
    print(word, flush=True)


async def until_told_to_stop() -> None:
    """Return once the stop has begun, so what waits on this was open at the signal."""
    from infra.app_loop import shutting_down

    while not shutting_down():
        await asyncio.sleep(0.01)


class Provider:
    """The provider process. With ``slow_exit`` a Stop is still ending it at the signal."""

    returncode = None
    mcp_config = None

    def __init__(self, slow_exit: bool = False) -> None:
        self.slow_exit = slow_exit
        self.on_event: Any = None

    def _request_terminate(self) -> None:
        return None

    async def terminate(self) -> None:
        if self.slow_exit and self.returncode is None:
            say("OPEN")
            await until_told_to_stop()
        self.returncode = 0

    close = terminate

    async def carry_on(self) -> None:
        """What the CLI does when its call fails: ask the model again, and end the Turn with that answer."""
        await asyncio.sleep(0.3)
        if self.returncode is None:
            await self.on_event({"kind": "result", "stop_reason": "end_turn", "result": "answered without the tool"})
        say(f"CLI {'answered' if self.returncode is None else 'killed'}")


def run_turn(thread_id: str, turn_id: str, *, spawned_by: str | None = None, slow_exit: bool = False) -> None:
    """Give the thread a live Claude Code process whose Turn has accepted its input."""
    from core.turn_core import BOOT_EPOCH
    from infra.database import get_db
    from infra.input_writes import begin_batch_write, settle_batch_write
    from infra.thread_driver import admit_input
    from infra.thread_input_types import TurnIdentity
    from subagents.cc_runtime_events import _make_on_event
    from subagents.cc_runtime_helpers import _default_broadcast
    from subagents.cc_runtime_state import _LIVE, _Live

    db = get_db()
    db.execute("INSERT INTO threads (id,user_id,model,spawned_by,created_at,updated_at) VALUES (?,?,?,?,?,?)",
               (thread_id, "user-1", MODEL, spawned_by, "t0", "t0"))
    db.commit()
    db.close()
    batch = admit_input(thread_id, role="user", content="first", intent="apply_now", message_id=f"{turn_id}:first",
                        turn_id=turn_id, boot_epoch=BOOT_EPOCH, admitted_at="t1").batch
    begin_batch_write(batch, attempt_id=f"{turn_id}:write", started_at="t1")
    settle_batch_write(f"{turn_id}:write", outcome="accepted")
    live = _Live(
        session=Provider(slow_exit), parent_thread_id=spawned_by, name=thread_id, turn_active=True,
        corsia_turn=TurnIdentity(turn_id, batch.turn_order), tool_registry=SimpleNamespace(), tool_token=TOKEN,
    )
    live.session.on_event = _make_on_event(live, thread_id, _default_broadcast, None)
    _LIVE.put(thread_id, live)


def send_second() -> None:
    from core.turn_core import BOOT_EPOCH
    from infra.thread_driver import admit_input

    admit_input(THREAD, role="user", content="second", intent="queue_after_turn", message_id="second",
                turn_id="unused", boot_epoch=BOOT_EPOCH, admitted_at="t2")


def tool(case: str):
    """The tool the open call runs: one that never returns, or the real delegate_stop."""
    async def execute(*_args, **_kwargs):
        if case == "delegate_stop":
            from tools.delegation_stop import DelegateStopTool

            return await DelegateStopTool().execute(WORKER, _thread_id=THREAD)
        say("OPEN")
        try:
            await asyncio.Event().wait()
        finally:
            if case == "carry_on":
                from infra.background_tasks import track_background_task
                from subagents.cc_runtime_state import _LIVE

                track_background_task(asyncio.create_task(_LIVE.get(THREAD).session.carry_on()))

    return execute


def open_fork() -> None:
    """A live side run whose tool call reaches the real fork boundary."""
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core.fork_runtime import ForkHandle, forget, handles

    cancel_event = asyncio.Event()

    async def run_call(operation, *_args):
        return await operation()

    task = asyncio.create_task(cancel_event.wait())
    task.add_done_callback(lambda done: forget("fork", done))
    handles["fork"] = ForkHandle(
        task, cancel_event, THREAD, kind=COMMENT_SIDE_RUN_KIND,
        tool_executor=run_call, tool_token=TOKEN, tool_registry=SimpleNamespace(execute=tool("fork")),
        request=SimpleNamespace(fork_id="fork", thread_id=THREAD, target=SimpleNamespace(catalog_id=MODEL)),
    )


def hold_result_for_checkpoint() -> None:
    """The tool returns at once; its result waits on a checkpoint whose provider never answers.

    That one is due, and the result's own record, are given. The attempt, the wait and their end are real.
    """
    import api.cc_attach as attach
    from core import checkpoint_runtime as runtime
    from core.checkpoint_types import CheckpointProviderForkRequest, CheckpointRequest
    from core.checkpoint_wait import await_checkpoint_or_stop, cancel_waiting_checkpoint
    from infra.database import get_db
    from subagents import harness_tool_bridge

    async def returned(*_args, turn_identity, **_kwargs):
        return SimpleNamespace(turn_identity=turn_identity)

    async def never_answers(_request, cancel_event):
        say("OPEN")
        await cancel_event.wait()

    async def settle(live, thread_id, _result, identity):
        db = get_db()
        through, seq = db.execute("SELECT id,seq FROM messages WHERE thread_id=? AND id<>'second'", (thread_id,)).fetchone()
        db.close()
        target = SimpleNamespace(harness="native", catalog_id="openai/test", provider="openai")
        record = await runtime.request_checkpoint(CheckpointRequest(
            id="checkpoint", thread_id=thread_id, history_epoch=0, previous_generation_id=None,
            through_seq=seq, through_message_id=through, trigger="pressure", mode="warm",
            source_harness="claude-code", source_model=MODEL, writer_harness=target.harness,
            writer_model=target.catalog_id, originating_turn_id=identity.turn_id, first_included_seq=seq, started_at="t2",
        ), CheckpointProviderForkRequest(
            fork_id="checkpoint", thread_id=thread_id, target=target, instruction="checkpoint",
            reasoning_effort=None, working_dir=os.environ["CORSIA_WORKSPACE"],
        ), owned=True)
        await await_checkpoint_or_stop(
            live.checkpoint_wait_scope, record.id, runtime.await_checkpoint, on_stop=cancel_waiting_checkpoint)
        return True

    attach.execute_tool = returned
    runtime._invoke = never_answers
    harness_tool_bridge.settle_cc_tool_result = settle


def loopback_socket() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    return sock


def main(case: str) -> None:
    # Refuse ambient or default state before importing any CORSIA module.
    assert os.environ["CORSIA_TEST_MODE"] == "1" and os.environ["CORSIA_ANALYTICS_DISABLE"] == "1"
    state = Path(os.environ["CORSIA_STATE_DIR"]).resolve()
    from infra import config

    assert config.DB_PATH.resolve().is_relative_to(state)

    import uvicorn
    from fastapi import FastAPI, Response

    import api.cc_attach as attach
    import main as backend
    from subagents.cc_runtime_state import _LIVE

    async def claimed(_live, _thread_id, body):
        return str(body["provider_tool_call_id"]), "step"

    # The provider's own record of the call, and the side run's page, are not what is tested.
    attach._claim_declared_tool_call = claimed
    import doceditor.side_run_scope as scope
    scope.authorize_tool = lambda *_args: None

    @asynccontextmanager
    async def lifespan(_app):
        async with backend.app.router.lifespan_context(backend.app):
            run_turn(THREAD, "open-turn", slow_exit=case == "stop")
            _LIVE.get(THREAD).tool_registry = SimpleNamespace(execute=tool(case))
            if case == "delegate_stop":
                run_turn(WORKER, "worker-turn", spawned_by=THREAD, slow_exit=True)
            if case == "fork":
                open_fork()
            if case == "checkpoint":
                hold_result_for_checkpoint()
            send_second()
            say("READY")
            yield

    app = FastAPI(lifespan=lifespan)

    @app.post("/__stop")
    async def stop():
        """What the Stop button runs."""
        from ws.stop_control import do_stop

        async def owns(*_args):
            return True

        receipt = await do_stop({"id": "user-1"}, THREAD, None, None, "open-turn", owns_thread_fn=owns)
        return {"outcome": receipt.outcome}

    async def never(request):
        """Open until its client leaves. Polling ``is_disconnected`` can swallow the cancel a forced quit sends."""
        say("HELD")
        while (await request.receive())["type"] != "http.disconnect":
            pass
        return Response()

    app.add_route("/__never", never)
    app.mount("/", backend.app)
    sock = loopback_socket()
    say(f"DB {config.DB_PATH.resolve()}")
    say(f"PORT {sock.getsockname()[1]}")
    # No timeout_graceful_shutdown: CORSIA's server has none, and it would end the open call itself.
    # run() picks the event loop as `python -m uvicorn` does. On asyncio's own loop, Python 3.12 and later
    # wait for open connections even after a forced quit (Server.wait_closed); uvloop does not.
    uvicorn.Server(uvicorn.Config(app, log_level="info", lifespan="on")).run(sockets=[sock])


if __name__ == "__main__":
    main(sys.argv[1])
