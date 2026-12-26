"""A same-Turn swap onto one checkpoint survives a newer one installing under it.

Issue #3858: input that outgrew the window adopts the installed checkpoint whose
tail still fits, while a newer background checkpoint is still being written. That
newer install retires the provider session the swap was prepared against. The
bridge route, checkpoint install, swap and replacement process are real; only the
moment each install lands is forced.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from loguru import logger

from cc_runtime_fixtures import cc_target, fake_claude, trust_live_tool_step_ids  # noqa: F401
from core import fork_runtime
from core.checkpoint_types import CheckpointProviderForkRequest, CheckpointRequest
from core.turn_core import TurnIdentity
from test_cc_tool_boundary_swap_disconnect import (
    _THREAD,
    _bridge_result,
    _retiring_live,
    _serve_bridge,
    _settled_status,
)
from test_checkpoint_hold_install_resume import _seed, _start_checkpoint
from vendor_account_fixtures import point_default_home

pytestmark = pytest.mark.usefixtures("signed_in_defaults")
DISCOVERED_MODELS = {"claude-code": (cc_target().catalog_id,)}


class _Swap:
    """One over-window tool boundary, with the pieces a case needs to force an order."""

    def __init__(self, target, tmp_path, release, await_checkpoint):
        self.target, self.tmp_path = target, tmp_path
        self.release, self.await_checkpoint = release, await_checkpoint
        self.launches: list = []
        self.rendered: list[str] = []
        self.redecisions: list[str] = []
        self.on_render = self.on_launch = None

    async def install(self, checkpoint_id: str) -> None:
        self.release.set()
        record = await asyncio.wait_for(self.await_checkpoint(checkpoint_id), 5)
        assert record.status == "installed"

    async def install_newest(self) -> None:
        from core import checkpoint_runtime as runtime

        await runtime.request_checkpoint(CheckpointRequest(
            id="newest-checkpoint", thread_id=_THREAD, history_epoch=0,
            previous_generation_id="new-checkpoint", through_seq=8, through_message_id="u8",
            trigger="manual", mode="warm", source_harness=self.target.harness,
            source_model=self.target.catalog_id, writer_harness=self.target.harness,
            writer_model=self.target.catalog_id, originating_turn_id=None,
            first_included_seq=8, started_at="t3",
        ), CheckpointProviderForkRequest(
            fork_id="newest-checkpoint", thread_id=_THREAD, target=self.target,
            instruction="checkpoint", reasoning_effort=None, working_dir=str(self.tmp_path),
        ))
        await self.install("newest-checkpoint")


@pytest.fixture
async def swap(isolated_db, monkeypatch, tmp_path, fake_claude):  # noqa: F811
    from api import cc_attach
    from core import checkpoint_runtime as runtime
    from infra.database import get_db
    from registry.service import register_cc_session
    from subagents import cc_startup_process, harness_checkpoint_resume, harness_tool_bridge
    from subagents.cc_runtime_state import _LIVE
    from subagents.cc_stream import CCStreamSession

    target = replace(cc_target(), context_window=32768)
    monkeypatch.setattr("llm.resolution.resolve_execution_target", lambda *_a, **_k: target)
    point_default_home("claude-code", tmp_path / "claude")
    db = get_db()
    _seed(db, target.catalog_id)
    # The already adopted floor and its tail fit, so the boundary rebuilds from them.
    db.execute("UPDATE messages SET content='FLOOR_TAIL_FITS' WHERE id='a6'")
    register_cc_session(_THREAD, "old-provider", checkpoint_generation_id="floor", db=db)
    db.commit()
    db.close()
    identity = TurnIdentity("turn-current", 0)
    server, serve_task, port = await _serve_bridge()
    old = _retiring_live(target, identity, tmp_path, port, monkeypatch, lambda: None)
    release, _waiting, await_checkpoint = await _start_checkpoint(
        monkeypatch, target, tmp_path, identity,
    )
    case = _Swap(target, tmp_path, release, await_checkpoint)

    async def execute_tool(*_args, **_kwargs):
        return _bridge_result(identity)

    def launch(session):
        case.launches.append(session)
        return [fake_claude]

    render = harness_checkpoint_resume.render_external_selection
    snapshot = cc_startup_process.prepare_startup_git_snapshot
    settle = harness_tool_bridge.settle_cc_tool_result
    outcome: asyncio.Future = asyncio.get_running_loop().create_future()

    async def observed_render(context, turn, selection, input_identity):
        prepared = await render(context, turn, selection, input_identity)
        case.rendered.append(selection.checkpoint_generation_id)
        if case.on_render is not None:
            await case.on_render(selection.checkpoint_generation_id)
        return prepared

    async def observed_snapshot(*args):
        await snapshot(*args)
        if case.on_launch is not None:
            await case.on_launch()

    async def observed_settle(*args):
        try:
            result = await settle(*args)
        except BaseException as error:
            outcome.set_result(error.__cause__)
            raise
        outcome.set_result(result)
        return result

    async def run():
        await old.session.start()
        return await asyncio.wait_for(asyncio.shield(outcome), 20)

    case.run = run
    monkeypatch.setattr(cc_attach, "execute_tool", execute_tool)
    monkeypatch.setattr(CCStreamSession, "build_cmd", launch)
    monkeypatch.setattr("subagents.cc_resume_transition._default_broadcast", lambda *_args: None)
    monkeypatch.setattr(harness_checkpoint_resume, "render_external_selection", observed_render)
    monkeypatch.setattr(cc_startup_process, "prepare_startup_git_snapshot", observed_snapshot)
    monkeypatch.setattr(harness_tool_bridge, "settle_cc_tool_result", observed_settle)
    sink = logger.add(
        lambda message: case.redecisions.append(message.record["message"]),
        level="INFO", filter=lambda record: record["message"].startswith("checkpoint.redecided"),
    )
    try:
        yield case
    finally:
        logger.remove(sink)
        release.set()
        server.should_exit = True
        await asyncio.wait_for(serve_task, 10)
        await fork_runtime.shutdown_forks()
        await runtime.shutdown_checkpoint_wakes()
        for session in [old.session, *case.launches]:
            await session.terminate()
        _LIVE.reset()


@pytest.mark.asyncio
@pytest.mark.parametrize("lands", ["after_render", "before_registration"])
async def test_swap_adopts_a_newer_checkpoint_that_installs_under_it(swap, lands):
    from registry.models import find_for_thread
    from subagents.cc_runtime_state import _LIVE

    async def on_render(checkpoint_id):
        if checkpoint_id == "floor":
            await swap.install("new-checkpoint")

    async def on_launch():
        swap.on_launch = None
        await swap.install("new-checkpoint")

    if lands == "after_render":
        swap.on_render = on_render
    else:
        swap.on_launch = on_launch

    assert await swap.run() is True
    assert swap.rendered == ["floor", "new-checkpoint"]
    assert swap.redecisions == [
        "checkpoint.redecided thread=held-thread turn=turn-current "
        "refused_checkpoint=floor newer_checkpoint=new-checkpoint"
    ]
    (replacement,) = swap.launches
    live = _LIVE.get(_THREAD)
    assert live.session is replacement and live.corsia_turn == TurnIdentity("turn-current", 0)
    registered = find_for_thread(_THREAD, "claude-code", "session")
    assert registered["external_id"] == replacement.session_id
    assert '"checkpoint_generation_id": "new-checkpoint"' in registered["metadata"]
    assert await _settled_status() == "completed"


@pytest.mark.asyncio
async def test_a_third_checkpoint_during_the_second_decision_is_left_to_the_next_boundary(swap):
    """The first install already retired the session, so nothing refuses this swap."""
    from infra.runtime_truth import _has_registered_cc_session, registered_checkpoint_id
    from registry.models import find_for_thread

    async def on_render(checkpoint_id):
        if checkpoint_id == "floor":
            await swap.install("new-checkpoint")
        elif checkpoint_id == "new-checkpoint":
            await swap.install_newest()

    swap.on_render = on_render
    assert await swap.run() is True
    assert swap.rendered == ["floor", "new-checkpoint"]
    assert len(swap.redecisions) == 1 and len(swap.launches) == 1
    registered = find_for_thread(_THREAD, "claude-code", "session")
    assert registered_checkpoint_id(registered) == "new-checkpoint"
    # The session is known to trail "newest-checkpoint", so it is not resumed as current.
    assert _has_registered_cc_session(_THREAD) is False


@pytest.mark.asyncio
async def test_a_second_refusal_fails_instead_of_deciding_again(swap):
    from registry.service import register_cc_session
    from subagents.cc_runtime_errors import CCPreparedDestinationStale

    async def on_render(checkpoint_id):
        if checkpoint_id == "floor":
            await swap.install("new-checkpoint")
        elif checkpoint_id == "new-checkpoint":
            await swap.install_newest()
            register_cc_session(_THREAD, "another-provider")

    swap.on_render = on_render
    assert isinstance(await swap.run(), CCPreparedDestinationStale)
    assert swap.rendered == ["floor", "new-checkpoint"]
    assert len(swap.redecisions) == 1
    assert swap.launches == []


@pytest.mark.asyncio
async def test_a_session_retired_with_no_newer_checkpoint_still_refuses_the_swap(swap):
    from infra.db_async import run_in_db
    from subagents.cc_runtime_errors import CCPreparedDestinationStale
    from subagents.cc_shutdown import retire_provider_session

    async def on_render(_checkpoint_id):
        await run_in_db(retire_provider_session, _THREAD)

    swap.on_render = on_render
    assert isinstance(await swap.run(), CCPreparedDestinationStale)
    assert swap.rendered == ["floor"]
    assert swap.redecisions == [] and swap.launches == []
