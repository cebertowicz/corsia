"""Capture the saved-entry review request from the stock Claude Code CLI."""

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from cc_receipt_stock_runtime import StockClaudeRuntime
from checkpoint_context_stock_fixtures import (
    BOUNDARY, CHECKPOINT_SECONDS, ORDINARY, STEP_SECONDS, THREAD, checkpoint_request, content_facts,
    edit_context, expected_facts, recorded_checkpoint, request_facts, seed_context,
    seed_thread, text_fields,
)
from contract.matrix_environment import guarded_command
from core import checkpoint_runtime, fork_cc
from subagents.cc_context_seed import build_cc_context_reconstruction


async def ordinary_turn(runtime, workspace):
    seed = build_cc_context_reconstruction(
        thread_id=THREAD, base_seed="Synthetic Claude fixture.",
        catalog_model_id=runtime.target.catalog_id, model_alias=runtime.target.transport_model,
        working_dir=str(workspace), project_id=None, is_subagent=False,
    )
    seed_file = workspace / "launch-seed.md"
    seed_file.write_text(seed.seed_text, encoding="utf-8")
    runtime.session.seed_file = str(seed_file)
    runtime.session.working_dir = str(workspace)
    # The CLI result is the boundary under test. The receipt fixture's foreground
    # callbacks expect a declared tool and a held Turn, which this text turn lacks.
    runtime.session._on_event = None
    process_exit = asyncio.get_running_loop().create_future()

    async def on_exit(code, stderr):
        if not process_exit.done():
            process_exit.set_result(f"exit {code}: {stderr}")

    runtime.session._on_exit = on_exit
    await runtime.session.start()
    result = asyncio.create_task(runtime.result_seen.wait())
    try:
        try:
            await runtime.session.feed(ORDINARY)
        except (RuntimeError, OSError):
            detail = await asyncio.wait_for(process_exit, STEP_SECONDS)
            raise AssertionError(f"Claude died before writing the ordinary turn: {detail}") from None
        done, _ = await asyncio.wait(
            (result, process_exit), timeout=STEP_SECONDS, return_when=asyncio.FIRST_COMPLETED,
        )
        detail = process_exit.result() if process_exit in done else "timed out"
        assert result in done, f"Claude produced no ordinary result: {detail}"
        assert runtime.raw_results[-1]["subtype"] == "success", runtime.raw_results[-1]
    finally:
        result.cancel()
        process_exit.cancel()
        await asyncio.gather(result, return_exceptions=True)
    assert any(ORDINARY in field for body in runtime.fixture.requests for field in text_fields(body))
    return content_facts("\n".join(text_fields(runtime.fixture.requests[-1])))


def guard_fork(monkeypatch, runtime, port):
    launch = fork_cc._spawn_process
    commands, processes = [], []

    def loopback_mcp_config(**_kwargs):
        config = runtime.root / "fork-mcp.json"
        config.write_bytes(Path(runtime.mcp_config).read_bytes())
        return str(config)

    monkeypatch.setattr("subagents.harness_tool_bridge.write_cc_mcp_config", loopback_mcp_config)

    async def spawn(argv, *, cwd, env):
        command = guarded_command(argv, port)
        commands.append(command)
        # The stock transport fixture's isolated environment, plus the fork's output
        # budget and thread identity. The other switches production sets for a fork
        # (bundled skills, memory, terminal title, silent-turn reminder) are absent.
        process_env = runtime.env | {
            key: env[key] for key in ("CLAUDE_CODE_MAX_OUTPUT_TOKENS", "CORSIA_THREAD_ID", "CORSIA_FORK_ID")
            if key in env
        }
        process = await launch(command, cwd=cwd, env=process_env)
        processes.append(process)
        return process

    monkeypatch.setattr(fork_cc, "_spawn_process", spawn)

    async def invoke(request):
        try:
            await asyncio.wait_for(checkpoint_runtime._invoke(request, asyncio.Event()), CHECKPOINT_SECONDS)
        except Exception as error:
            if processes and processes[-1].returncode is not None:
                stderr = await asyncio.wait_for(processes[-1].stderr.read(), STEP_SECONDS)
                if stderr:
                    raise AssertionError(f"Claude checkpoint exited: {stderr.decode(errors='replace')}") from error
            raise
        assert len(commands) == 1, "checkpoint must launch one separate guarded Claude process"

    return invoke


@pytest.mark.integration
@pytest.mark.asyncio
async def test_warm_checkpoint_keeps_claude_launch_context_and_reviews_current_files(isolated_db, tmp_path, monkeypatch):
    workspace = seed_context(tmp_path / "workspace", monkeypatch)
    runtime = StockClaudeRuntime("checkpoint", tmp_path, monkeypatch, first_request_tool=False)
    runtime.target = replace(runtime.target, context_window=262144)
    try:
        await runtime.prepare(seed=seed_thread, checkpoint_generation_id=None)
        port = runtime.server.sockets[0].getsockname()[1]
        invoke = guard_fork(monkeypatch, runtime, port)
        ordinary = await ordinary_turn(runtime, workspace)
        assert len(runtime.launches) == 1
        await edit_context(workspace)
        source = await fork_cc.capture_warm_source(
            THREAD, BOUNDARY, target=runtime.target, binary=runtime.binary, live=runtime.live,
        )
        assert source is not None, "Claude's completed ordinary turn must supply a warm transcript"
        before = len(runtime.fixture.requests)
        request = checkpoint_request(runtime.target, runtime.binary, workspace,
                                     warm_source=source, mcp_config=runtime.mcp_config)
        await invoke(request)
        body = recorded_checkpoint(runtime.fixture.requests[before:])
        expected = expected_facts(warm=True, shared_context=True)
        assert {"ordinary": ordinary, **request_facts(body)} == {"ordinary": expected["shared"], **expected}
    finally:
        await runtime.close()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cold_claude_checkpoint_gets_destination_files_in_review(isolated_db, tmp_path, monkeypatch):
    workspace = seed_context(tmp_path / "workspace", monkeypatch)
    runtime = StockClaudeRuntime("checkpoint", tmp_path, monkeypatch, first_request_tool=False)
    runtime.target = replace(runtime.target, context_window=262144)
    try:
        await runtime.prepare(seed=seed_thread, checkpoint_generation_id=None)
        port = runtime.server.sockets[0].getsockname()[1]
        invoke = guard_fork(monkeypatch, runtime, port)
        request = checkpoint_request(runtime.target, runtime.binary, workspace, mcp_config=runtime.mcp_config)
        await invoke(request)
        assert not runtime.launches, "cold admission must not start an ordinary Claude process"
        body = recorded_checkpoint(runtime.fixture.requests)
        assert request_facts(body) == expected_facts(warm=False, shared_context=False)
    finally:
        await runtime.close()
