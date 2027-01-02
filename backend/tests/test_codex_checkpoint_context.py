"""Capture the saved-entry review request from the stock Codex CLI."""

import asyncio
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest

from checkpoint_context_stock_fixtures import (
    BOUNDARY, CHECKPOINT_SECONDS, ORDINARY, STEP_SECONDS, THREAD, checkpoint_request, content_facts,
    edit_context, expected_facts, recorded_checkpoint, request_facts, seed_context,
    seed_thread, text_fields,
)
from codex_receipt_stock_fixtures import ResponsesPeer
from contract.matrix_environment import guarded_command, isolated_environment
from core import checkpoint_runtime, fork_codex
from history.types import PortableHistoryProjection
from infra.database import get_db
from registry.service import register_codex_thread
from subagents.codex_app_server import CodexAppServerSession
from subagents.codex_context_reconstruction import build_codex_context_reconstruction
from subagents.harness_tool_bridge import build_tool_registry, dynamic_tool_definitions
from test_checkpoint_external_adapters import _target
from test_codex_stock_receipt_boundary import start_with_ci_budget
from vendor_account_fixtures import signed_in_default

MODEL = "codex/gpt-5.4"
TARGET = replace(_target("codex"), catalog_id=MODEL, transport_model="gpt-5.4", expected_reported_model="gpt-5.4")


def seed_account(env, tmp_path):
    account = signed_in_default("codex")
    source_home = tmp_path / "codex-source"
    source_home.mkdir()
    db = get_db()
    try:
        db.execute(
            "UPDATE vendor_accounts SET source_home=?, runtime_home=? WHERE id=?",
            (str(source_home), env["CODEX_HOME"], account["id"]),
        )
        db.commit()
        signed_in_default("codex", db=db, models=(MODEL,))
        seed_thread(db, MODEL)
        db.commit()
    finally:
        db.close()


@pytest.fixture
async def stock_codex(isolated_db, tmp_path, monkeypatch):
    binary = shutil.which("codex")
    assert binary, "stock Codex CLI is required for this explicitly selected integration test"
    workspace = seed_context(tmp_path / "workspace", monkeypatch)
    env = isolated_environment(tmp_path, workspace, tmp_path / "state")
    await asyncio.to_thread(seed_account, env, tmp_path)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    peer = ResponsesPeer(tool_number=0)  # Every response is text and completes immediately.
    server = await asyncio.start_server(peer.respond, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    launches = []
    build_cmd = CodexAppServerSession.build_cmd

    def loopback_command(session):
        command = build_cmd(session)
        catalog = next(i for i, value in enumerate(command) if value.startswith("model_catalog_json="))
        assert command[catalog - 1] == "-c"
        # Use the pinned stock CLI's built-in model metadata, as in the receipt proof.
        del command[catalog - 1:catalog + 1]
        command += [
            "-c", 'model_provider="fixture"',
            "-c", 'model_providers.fixture={name="Local fixture",'
            f'base_url="http://127.0.0.1:{port}/v1",wire_api="responses",requires_openai_auth=false}}',
            "-c", "analytics.enabled=false", "-c", "check_for_update_on_startup=false",
        ]
        launches.append(session)
        return guarded_command(command, port)

    def isolated_env(session):
        assert Path(session.codex_home).is_relative_to(tmp_path)
        return env | {"CODEX_HOME": session.codex_home}

    monkeypatch.setattr(CodexAppServerSession, "build_cmd", loopback_command)
    monkeypatch.setattr(CodexAppServerSession, "build_env", isolated_env)
    try:
        yield binary, workspace, env, peer, launches
    finally:
        server.close()
        await server.wait_closed()
        await peer.close()


async def ordinary_turn(binary, workspace, env, peer):
    seed = build_codex_context_reconstruction(
        thread_id=THREAD, user_text=ORDINARY, working_dir=str(workspace), project_id=None,
        model=MODEL, model_context_window=TARGET.context_window,
        history_projection=PortableHistoryProjection(1, THREAD, 0, None, None, (), True),
    )
    registry = await asyncio.to_thread(build_tool_registry, str(workspace))
    session = CodexAppServerSession(
        binary=binary, task=None, working_dir=str(workspace), model=TARGET.transport_model,
        codex_home=env["CODEX_HOME"], corsia_thread_id=THREAD, ephemeral=False,
        tool_registry=registry, dynamic_tools=dynamic_tool_definitions(registry),
    )
    try:
        assert await start_with_ci_budget(session)
        assert await asyncio.wait_for(session.start_turn(seed.task_text), STEP_SECONDS)
        completed = session._completed_turns[session.active_turn_id]
        await asyncio.wait_for(asyncio.shield(completed), STEP_SECONDS)
        rollout = Path(session._tool_requests.rollout_path)
        assert rollout.is_relative_to(Path(env["CODEX_HOME"]) / "sessions")
        await asyncio.to_thread(register_codex_thread, THREAD, session.thread_id, rollout_path=str(rollout))
    finally:
        await session.terminate(timeout=STEP_SECONDS)
    body, = peer.requests
    fields = "\n".join(text_fields(body))
    assert ORDINARY in fields
    return content_facts(fields)


async def invoke(request, launches):
    before = len(launches)
    try:
        await asyncio.wait_for(checkpoint_runtime._invoke(request, asyncio.Event()), CHECKPOINT_SECONDS)
    except Exception as error:
        if len(launches) > before and launches[-1]._stderr:
            stderr = launches[-1]._stderr.decode(errors="replace")
            raise AssertionError(f"Codex checkpoint exited: {stderr}") from error
        raise
    assert len(launches) == before + 1, "checkpoint must launch one separate guarded Codex process"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_warm_checkpoint_keeps_codex_rollout_context_and_reviews_current_files(stock_codex):
    binary, workspace, env, peer, launches = stock_codex
    ordinary = await ordinary_turn(binary, workspace, env, peer)
    assert len(launches) == 1
    await edit_context(workspace)
    source = await fork_codex.capture_warm_source(THREAD, BOUNDARY, target=TARGET, binary=binary)
    assert source is not None, "Codex's registered ordinary rollout must supply the warm source"
    before = len(peer.requests)
    request = await asyncio.to_thread(checkpoint_request, TARGET, binary, workspace, warm_source=source)
    await invoke(request, launches)
    body = recorded_checkpoint(peer.requests[before:])
    expected = expected_facts(warm=True, shared_context=True)
    assert {"ordinary": ordinary, **request_facts(body)} == {"ordinary": expected["shared"], **expected}
    assert peer.errors == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cold_codex_checkpoint_gets_destination_files_in_review(stock_codex):
    binary, workspace, _, peer, launches = stock_codex
    request = await asyncio.to_thread(checkpoint_request, TARGET, binary, workspace)
    await invoke(request, launches)
    body = recorded_checkpoint(peer.requests)
    assert request_facts(body) == expected_facts(warm=False, shared_context=False)
    assert peer.errors == []
