"""A side run that hangs frees its page at the wall, and a page left open waits for the main run.

The wall only sets the run's stop event and then waits for the run to return (``comment_side_run_runtime._run``),
so each adapter must return on that event: a provider call that never answers, on Native, Claude Code and Codex,
and a shell command that never exits, whose process group is dead afterwards. The page then goes where any
failed run's page goes, for each state of the main run.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import sys
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from doc_feedback_helpers import add_person_comment, feedback_nodes, seed_document, seed_thread
from doceditor import comments, feedback_answered, page_claims
from infra.database import get_db, write_transaction
from page_claim_helpers import side_run_page
from plan_execution_helpers import SchemaProbeTool, finish_turn, open_turn, registry_of
from plans import service
from plans.boundary import PlanActor, mutate
from test_checkpoint_provider_adapters import _request, _source, _target

pytestmark = pytest.mark.usefixtures("signed_in_defaults")
WALL = 0.2
OWNER = PlanActor("owner", "owner-token", None)


@pytest.fixture
def started(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", calls.append)
    return calls


@pytest.fixture
def wall(monkeypatch):
    """The wall cut short; usage recording and the drive after commit recorded instead of run."""
    from core import comment_side_run_runtime as runtime

    async def unbound(request):
        return request

    driven: list[list[str]] = []

    async def drive(threads):
        driven.append(list(threads))

    monkeypatch.setattr(runtime, "SIDE_RUN_WALL_SECONDS", WALL)
    monkeypatch.setattr(runtime, "bind_usage", unbound)
    monkeypatch.setattr(runtime, "_drive", drive)
    return driven


def _run_to_the_wall(monkeypatch, fork_id: str, adapter) -> None:
    """Run the side run's own task body with ``adapter`` as its provider; it must end within the bound.

    The wall's clock starts when the adapter calls ``hanging``, once the call that never ends has started.
    Counted from the run's start, a busy machine could pass the wall before there was anything to stop.
    """
    from core import comment_side_run_runtime as runtime

    async def run():
        loop = asyncio.get_running_loop()
        call_later, held = loop.call_later, []

        def hold_the_wall(delay, callback, *args):
            if held or delay != WALL:
                return call_later(delay, callback, *args)
            held.append(callback)
            return SimpleNamespace(cancel=held.clear)

        def hanging():
            (expire,) = held
            call_later(WALL, expire)

        async def invoke(_fork_id, request, cancel_event):
            return await adapter(request, cancel_event, hanging)

        monkeypatch.setattr(loop, "call_later", hold_the_wall)
        monkeypatch.setattr(runtime, "_invoke", invoke)
        cancel_event = asyncio.Event()
        await asyncio.wait_for(runtime._run(fork_id, SimpleNamespace(fork_id=fork_id), cancel_event), timeout=15)
        assert cancel_event.is_set()

    asyncio.run(run())


# --- the three adapters, each with a provider call that never answers -----------------------------------------


async def _native_hangs(cancel_event, hanging, *, seen: dict, patch) -> Any:
    from core import fork_native as native
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND

    async def completion(**_kwargs):
        seen["called"] = True
        hanging()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            seen["cancelled"] = True
            raise

    async def agent():
        return SimpleNamespace(max_iterations=4, tools=None)

    patch.setattr(native, "_get_agent", agent)
    patch.setattr(native, "_chat_completion", completion)
    patch.setattr(native, "_provider_params", lambda _model: {})
    return await native.invoke_fork(_request(_source(native)), cancel_event, kind=COMMENT_SIDE_RUN_KIND)


async def _cc_hangs(cancel_event, hanging, *, seen: dict, patch) -> Any:
    """The Claude Code process takes its input and never writes or exits until it is stopped."""
    from core import fork_cc as cc
    from core import fork_cc_cold, fork_cc_commands
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from subagents.cc_stream_frames import build_user_frame
    from test_checkpoint_external_adapters import WaitingProcess

    async def prepare(_process, request, _cancel, _on_input, _spawned_at):
        return build_user_frame("Answer the comments on Design.")

    process = WaitingProcess()

    async def spawn(*_args, **_kwargs):
        seen["called"] = True
        hanging()
        return process

    patch.setattr(fork_cc_cold, "prepare_cold_payload", prepare)
    patch.setattr(fork_cc_commands, "cold_command", lambda _request, _kind, **_kwargs: ["claude"])
    patch.setattr(cc, "_fork_env", lambda *_args: {})
    patch.setattr(cc, "_spawn_process", spawn)
    seen["process"] = process
    request = replace(_request(None), target=_target("claude-code"))
    return await cc._invoke_fork(request, cancel_event, kind=COMMENT_SIDE_RUN_KIND)


async def _codex_hangs(cancel_event, hanging, *, seen: dict, home: Path, patch) -> Any:
    """The Codex app-server session starts and never finishes its turn until it is stopped."""
    from connections.account_operation import prepare_operation_home
    from core import fork_codex as codex
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core.fork_account import admit_fork
    from core.fork_fit import ColdFoldInput

    class Session:
        def __init__(self, **kwargs):
            self.terminated = 0

        async def start(self):
            seen["called"] = True
            hanging()
            await asyncio.Future()

        async def terminate(self):
            self.terminated += 1
            seen["terminated"] = self.terminated

    patch.setattr("subagents.codex_app_server.CodexAppServerSession", Session)
    request = replace(_request(None), target=_target("codex"), tool_registry=object())
    request = prepare_operation_home(admit_fork(request), home, kind="comment_side_run")
    return await codex._run_app_server_fork(
        request, None, source_home=home, isolated_home=home, cwd=str(home), cancel_event=cancel_event,
        cold_input=ColdFoldInput((), 10, None, 0), kind=COMMENT_SIDE_RUN_KIND,
    )


def _adapter(harness: str, seen: dict, tmp_path: Path, patch):
    if harness == "native":
        return lambda _given, cancel, hanging: _native_hangs(cancel, hanging, seen=seen, patch=patch)
    if harness == "claude-code":
        return lambda _given, cancel, hanging: _cc_hangs(cancel, hanging, seen=seen, patch=patch)
    return lambda _given, cancel, hanging: _codex_hangs(cancel, hanging, seen=seen, home=tmp_path, patch=patch)


@pytest.fixture
def vendor_thread(isolated_db):
    from native_checkpoint_fixtures import seed_vendor_checkpoint_thread

    seed_vendor_checkpoint_thread([_target(harness) for harness in ("native", "claude-code", "codex")])


# --- the page, for each state of the main run --------------------------------------------------------------


def _held_by_a_side_run(db, state: str) -> tuple[str, str]:
    """A side run holds the page; main is on unrelated work, free, or working the page task. (page, fork_id)."""
    if state == "related":
        seed_thread(db, "owner")
        artifact_id = seed_document(db, "owner")
        add_person_comment(db, artifact_id)
        (node,) = feedback_nodes(db, "owner")
        page, fork_id = str(node["id"]), "side-run-wall"
        db.execute("UPDATE doc_page_claims SET holder='fork', fork_id=? WHERE node_id=?", (fork_id, page))
        db.commit()
        open_turn(db, "owner")
        assert page_claims.main_state(db, "owner", page) == page_claims.RELATED
        return page, fork_id
    _artifact_id, _root, page, fork_id = side_run_page(db)
    if state == "free":
        finish_turn(db, "turn-1")
        assert page_claims.main_state(db, "owner", page) == page_claims.FREE
    else:
        assert page_claims.main_state(db, "owner", page) == page_claims.UNRELATED
    return page, fork_id


def _wakes(db) -> list[str]:
    return [str(row[0]) for row in db.execute(
        "SELECT id FROM messages WHERE thread_id='owner' AND id LIKE 'plan-wake:%' AND delivery_state='queued' "
        "AND active_turn_id IS NULL")]


def _assert_routed_as_a_failure(db, page: str, fork_id: str, state: str, wakes_before: list[str]) -> None:
    claim = page_claims.holder(db, page)
    assert db.execute("SELECT 1 FROM doc_page_claims WHERE fork_id=?", (fork_id,)).fetchone() is None
    new_wakes = [wake for wake in _wakes(db) if wake not in wakes_before]
    if state == "unrelated":
        # Let go; what the run was given waits, owed, for main's next break.
        assert claim is None and feedback_answered.owed_batches(db, page) and new_wakes == []
    elif state == "free":
        assert (claim["holder"], claim["fork_id"]) == (page_claims.MAIN, None) and len(new_wakes) == 1
    else:
        assert (claim["holder"], claim["fork_id"]) == (page_claims.MAIN, None)


@pytest.mark.parametrize("state", ["unrelated", "free", "related"])
@pytest.mark.parametrize("harness", ["native", "claude-code", "codex"])
def test_a_provider_call_that_never_answers_ends_at_the_wall_and_the_page_routes_as_a_failure(
        isolated_db, vendor_thread, started, wall, monkeypatch, tmp_path, caplog, harness, state):
    from core import comment_side_run_runtime as runtime

    db = get_db()
    try:
        page, fork_id = _held_by_a_side_run(db, state)
        wakes_before = _wakes(db)
    finally:
        db.close()
    seen: dict = {}
    with caplog.at_level(logging.INFO, logger=runtime.__name__):
        _run_to_the_wall(monkeypatch, fork_id, _adapter(harness, seen, tmp_path, monkeypatch))

    assert seen["called"]
    if harness == "native":
        assert seen["cancelled"]  # the provider call itself was cancelled, not only its caller
    elif harness == "claude-code":
        assert seen["process"].terminated >= 1 and seen["process"].returncode is not None
    else:
        assert seen["terminated"] >= 1
    assert f"comment side run end fork_id={fork_id} outcome=wall " in caplog.text
    db = get_db()
    try:
        _assert_routed_as_a_failure(db, page, fork_id, state, wakes_before)
        assert started == ([] if state == "related" else [fork_id])  # no run started again
    finally:
        db.close()


# --- a shell command that never exits ------------------------------------------------------------------------


class _Shell(SchemaProbeTool):
    """``bash`` through the process owner's foreground path, the one the shell tool's commands run on."""

    def __init__(self, owner, hanging) -> None:
        super().__init__("bash", {"command": {"type": "string"}}, required=("command",))
        self.owner = owner
        self.hanging = hanging
        self.pids: list[int] = []

    async def execute(self, **kwargs: Any) -> str:
        task = asyncio.ensure_future(self.owner.spawn(
            [sys.executable, "-c", "import time;time.sleep(600)"], thread_id="owner", turn_id="turn-1",
            cwd=Path.cwd(), env=os.environ, timeout_seconds=600.0, background=False,
        ))
        while not self.owner.running_records():
            await asyncio.sleep(0.01)
        self.pids.append(self.owner.running_records()[0].pid)
        self.hanging()
        result = await task
        return str(result.stdout)


def _pid_absent(pid: int) -> bool:
    import psutil

    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def test_a_shell_command_that_never_exits_ends_at_the_wall_and_its_process_is_dead(
        isolated_db, vendor_thread, started, wall, monkeypatch, tmp_path, caplog):
    from core import comment_side_run_runtime as runtime
    from core import fork_native as native
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core import fork_native_tools
    from host_access.processes import ProcessOwner
    from llm.router import LLMResponse, ToolCallRequest

    db = get_db()
    try:
        page, fork_id = _held_by_a_side_run(db, "unrelated")
        wakes_before = _wakes(db)
    finally:
        db.close()
    holder: dict = {}

    async def adapter(_given, cancel_event, hanging):
        owner = ProcessOwner(runtime_dir=tmp_path, term_grace_seconds=0.1, kill_grace_seconds=1.0)
        shell = _Shell(owner, hanging)
        holder["shell"] = shell
        calls = []

        async def completion(**_kwargs):
            calls.append(1)
            if len(calls) == 1:
                return LLMResponse(content=None, tool_calls=[
                    ToolCallRequest(id="call-1", name="bash", arguments={"command": "sleep 600"})])
            await asyncio.Future()

        async def agent():
            return SimpleNamespace(max_iterations=4, tools=registry_of(shell))

        async def fits(*_args, **_kwargs):
            return True

        monkeypatch.setattr(native, "_get_agent", agent)
        monkeypatch.setattr(native, "_chat_completion", completion)
        monkeypatch.setattr(native, "_provider_params", lambda _model: {})
        monkeypatch.setattr(fork_native_tools, "input_fits_off_loop", fits)
        request = replace(_request(_source(native)), fork_id=fork_id, thread_id="owner")
        try:
            return await native.invoke_fork(request, cancel_event, kind=COMMENT_SIDE_RUN_KIND)
        finally:
            # Read before the test's own cleanup, which would end a process the wall had left running.
            holder["alive"] = [pid for pid in shell.pids if not _pid_absent(pid)]
            holder["live_count"] = owner.live_count()
            await owner.shutdown()

    with caplog.at_level(logging.INFO, logger=runtime.__name__):
        _run_to_the_wall(monkeypatch, fork_id, adapter)

    assert len(holder["shell"].pids) == 1
    assert holder["alive"] == [] and holder["live_count"] == 0
    assert f"comment side run end fork_id={fork_id} outcome=wall " in caplog.text
    db = get_db()
    try:
        _assert_routed_as_a_failure(db, page, fork_id, "unrelated", wakes_before)
    finally:
        db.close()


# --- a clean end that leaves a comment open, main busy ------------------------------------------------------


def _mutate(db, node_id: str, operation: str, actor: PlanActor, **params) -> dict:
    """A plan call as the agent's tools make it: in a write transaction, so its break runs after commit."""
    node = service._node_row(db, node_id)
    with write_transaction(db, scope="test_side_run_wall_plan") as connection:
        return mutate(str(node["plan_id"]), operation,
                      {"node_id": node_id, "expected_revision": node["revision"], **params}, actor=actor,
                      provenance="test.side_run_wall", mutation_id=uuid.uuid4().hex, db=connection).result


def test_a_clean_end_with_a_comment_open_leaves_it_for_main_which_answers_it_and_marks_the_task_done(
        isolated_db, started, wall):
    from core import comment_side_run_runtime as runtime

    db = get_db()
    try:
        artifact_id, root, page, fork_id = side_run_page(db)
        assert page_claims.main_state(db, "owner", page) == page_claims.UNRELATED
    finally:
        db.close()

    asyncio.run(runtime.ended(fork_id, SimpleNamespace(raw_body="I couldn't settle this one.")))

    db = get_db()
    try:
        # The run let go; what it was given and left open waits for main, and no run starts for it.
        assert page_claims.holder(db, page) is None and started == [fork_id]
        assert feedback_answered.unanswered(db, page)
        main = dataclasses.replace(OWNER, turn_id="turn-1")
        # Main's next break: it moves the page task up, sets its own task aside and starts the page task in
        # the same write, and takes the page with the comment still open.
        (busy,) = [str(row[0]) for row in db.execute(
            "SELECT node_id FROM plan_node_attempts WHERE executor_thread_id='owner' AND released_at IS NULL")]
        assert busy != page
        _mutate(db, page, "reorder", main, order_key=0)
        watched = _mutate(db, busy, "arm_watch", main, condition={"type": "deadline", "value": "2030-01-01T00:00:00+00:00"},
                reason="Back to it after the page.", next_node_id=page)
        claim = page_claims.holder(db, page)
        assert watched["next"]["named"]["started"], watched["next"]
        assert claim is not None and claim["holder"] == page_claims.MAIN
        owed = feedback_answered.owed_batches(db, page)
        assert owed and {str(row[0]) for row in db.execute(
            f"SELECT given_run FROM doc_feedback_batches WHERE id IN ({','.join('?' for _ in owed)})", owed)} == {
            feedback_answered.MAIN}
        with write_transaction(db, scope="test_side_run_wall_reply") as connection:
            comments.create(artifact_id, body="Answered here.", author="Owner", author_kind="agent",
                            author_thread_id="owner", parent_id=root["id"], client_id=uuid.uuid4().hex[:12],
                            db=connection)
        assert not feedback_answered.unanswered(db, page)
        _mutate(db, page, "mark_done", main, evidence="Answered on the page.", verification_result="passed")
        assert service._node_row(db, page)["state"] == "accepted"  # mark_done's settled state
    finally:
        db.close()
