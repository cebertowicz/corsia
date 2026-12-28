"""A checkpoint waits for a CORSIA tool server that is still connecting (corsia#3857).

Admission used to read the server's status once and refuse on any answer, so a server a few
seconds from ready stopped the thread with most of the 30 s deadline unused.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace

import pytest

from core import fork_cc_cold as cold
from core.checkpoint_fork_kind import CHECKPOINT_KIND
from core.fork_account import admit_fork
from core.fork_cc_io import communicate_fork
from core.fork_types import ProviderForkRejected
from tests.test_checkpoint_cold_budget import (
    _admission,
    _claude_process,
    seeded_cc_thread as seeded_cc_thread,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.usefixtures("signed_in_defaults", "seeded_cc_thread"),
]


def _connecting(monkeypatch, *statuses: str, tools_after_reads: int | None = 2):
    """A Claude process whose server reports each status in turn, then repeats the last.

    Its tools count from the given context read on; None means they never do.
    """
    cc, process, _launches = _claude_process(monkeypatch, init_mcp_status="pending", mcp_tokens=0)
    monkeypatch.setattr(cold, "_MCP_RECHECK_S", 0.001)
    left, asked = list(statuses), {"mcp_status": 0, "get_context_usage": 0}
    write = process.write

    def answer(data):
        for subtype in asked:
            if f'"subtype": "{subtype}"'.encode() in data:
                asked[subtype] += 1
                if subtype == "mcp_status":
                    process.mcp_status = left.pop(0) if len(left) > 1 else left[0]
                elif tools_after_reads is not None and asked[subtype] >= tools_after_reads:
                    process.mcp_tokens = 17_169
        write(data)

    process.write = answer
    request = replace(
        _admission(monkeypatch, "claude-code").provider_request, mcp_config="fixture-mcp.json",
    )
    return cc, process, request, asked


async def _run(cc, request, cancel=None):
    return await cc.invoke_fork(request, cancel or asyncio.Event(), kind=CHECKPOINT_KIND)


async def _warm(process, request):
    """The same exchange for a fork that continues a warm session."""
    warm = admit_fork(replace(request, warm_source=object()))
    return await communicate_fork(process, warm, asyncio.Event(), kind=CHECKPOINT_KIND, spawned_at=time.monotonic())


async def test_a_pending_server_that_connects_is_admitted(monkeypatch):
    cc, process, request, asked = _connecting(monkeypatch, "pending", "pending", "connected")
    result = await _run(cc, request)
    assert result.raw_body == "checkpoint body"
    assert len(process.user_inputs) == 1
    assert asked == {"mcp_status": 3, "get_context_usage": 2}


async def test_a_server_that_connects_before_its_tools_count_is_still_waited_for(monkeypatch):
    cc, process, request, asked = _connecting(
        monkeypatch, "pending", "connected", tools_after_reads=4)
    await _run(cc, request)
    assert len(process.user_inputs) == 1
    assert asked["get_context_usage"] == 4


async def test_a_server_pending_to_the_deadline_is_refused_with_its_status(monkeypatch):
    monkeypatch.setattr(cold, "_CONTEXT_ADMISSION_TIMEOUT_S", 0.1)
    cc, process, request, asked = _connecting(monkeypatch, "pending")
    with pytest.raises(ProviderForkRejected, match=r"did not load.*MCP status: pending"):
        await _run(cc, request)
    assert asked["mcp_status"] > 1
    assert process.user_inputs == []
    assert process.terminated


async def test_a_look_cut_short_by_the_deadline_still_names_pending(monkeypatch):
    monkeypatch.setattr(cold, "_CONTEXT_ADMISSION_TIMEOUT_S", 0.1)
    cc, process, request, asked = _connecting(monkeypatch, "pending")
    answer = process.write
    process.write = lambda data: None if asked["mcp_status"] else answer(data)
    with pytest.raises(ProviderForkRejected, match=r"did not load.*MCP status: pending"):
        await _run(cc, request)
    assert process.user_inputs == []


@pytest.mark.parametrize("status", ["failed", "needs-auth", "disabled"])
async def test_a_server_that_stops_connecting_is_refused_at_once(monkeypatch, status):
    cc, process, request, asked = _connecting(monkeypatch, "pending", status)
    with pytest.raises(ProviderForkRejected, match=rf"did not load.*MCP status: {status}"):
        await asyncio.wait_for(_run(cc, request), 5)
    assert asked["mcp_status"] == 2
    assert process.user_inputs == []


async def test_a_server_connected_by_the_first_look_is_still_waited_for(monkeypatch):
    """It connected after the context was read, so that context can't show its tools."""
    cc, process, request, asked = _connecting(monkeypatch, "connected", tools_after_reads=3)
    await asyncio.wait_for(_run(cc, request), 5)
    assert len(process.user_inputs) == 1
    assert asked == {"mcp_status": 2, "get_context_usage": 3}


async def test_a_server_failed_by_the_first_look_is_refused_at_once(monkeypatch):
    cc, process, request, asked = _connecting(monkeypatch, "failed", tools_after_reads=None)
    with pytest.raises(ProviderForkRejected, match=r"did not load.*MCP status: failed"):
        await asyncio.wait_for(_run(cc, request), 5)
    assert asked == {"mcp_status": 1, "get_context_usage": 1}
    assert process.user_inputs == []


@pytest.mark.parametrize("closed_input", [True, False])
async def test_a_process_that_dies_during_the_wait_is_refused_as_an_exit(monkeypatch, closed_input):
    cc, process, request, asked = _connecting(monkeypatch, "pending")
    answer = process.write

    def exited(data):
        if not asked["mcp_status"]:
            answer(data)
        elif closed_input:
            raise BrokenPipeError
        else:
            process.stdout.feed_eof()

    process.write = exited
    with pytest.raises(ProviderForkRejected, match=r"exited before.*MCP status: pending"):
        await asyncio.wait_for(_run(cc, request), 5)
    assert process.user_inputs == []


@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("error", [BrokenPipeError, ConnectionResetError])
async def test_a_process_that_dies_after_connecting_is_a_refusal(monkeypatch, warm, error):
    cc, process, request, asked = _connecting(monkeypatch, "pending", "connected")
    answer = process.write

    def closed_pipe(data):
        if asked["mcp_status"] == 2 and b'"get_context_usage"' in data:
            raise error("Connection lost")
        answer(data)

    process.write = closed_pipe
    with pytest.raises(ProviderForkRejected, match=r"exited before.*MCP status: connected"):
        await asyncio.wait_for(_warm(process, request) if warm else _run(cc, request), 5)
    assert process.user_inputs == []
    assert process.terminated


async def test_a_process_that_dies_before_the_first_look_is_a_refusal(monkeypatch):
    cc, process, request, _asked = _connecting(monkeypatch, "pending")

    def closed_pipe(_data):
        raise ConnectionResetError("Connection lost")

    process.write = closed_pipe
    with pytest.raises(ProviderForkRejected, match=r"exited before.*init status: not received"):
        await asyncio.wait_for(_run(cc, request), 5)
    assert process.user_inputs == []


@pytest.mark.parametrize("statuses", [("pending", "connected"), ("connected",)])
async def test_tools_that_never_count_are_refused_at_the_deadline_naming_connected(
    monkeypatch, statuses,
):
    monkeypatch.setattr(cold, "_CONTEXT_ADMISSION_TIMEOUT_S", 0.1)
    cc, process, request, _asked = _connecting(monkeypatch, *statuses, tools_after_reads=None)
    with pytest.raises(ProviderForkRejected, match=r"MCP status: connected"):
        await asyncio.wait_for(_run(cc, request), 5)
    assert process.user_inputs == []


async def test_a_warm_fork_waits_for_a_pending_server_too(monkeypatch):
    _cc, process, request, asked = _connecting(monkeypatch, "pending", "pending", "connected")
    await asyncio.wait_for(_warm(process, request), 5)
    assert len(process.user_inputs) == 1
    assert asked == {"mcp_status": 3, "get_context_usage": 2}


async def test_stop_ends_the_wait(monkeypatch):
    cc, process, request, asked = _connecting(monkeypatch, "pending")
    cancel = asyncio.Event()
    operation = asyncio.create_task(_run(cc, request, cancel))
    async with asyncio.timeout(5):
        while asked["mcp_status"] < 3 and not operation.done():
            await asyncio.sleep(0.001)
    cancel.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(operation, 5)
    assert process.terminated
    assert process.user_inputs == []


async def test_the_log_line_names_each_status_the_wait_saw(monkeypatch):
    lines = []
    monkeypatch.setattr(cold.logger, "info", lambda text, *args: lines.append(text.format(*args)))
    cc, _process, request, _asked = _connecting(monkeypatch, "pending", "pending", "connected")
    await _run(cc, request)
    admission = [line for line in lines if line.startswith("checkpoint.cold_admission")]
    assert len(admission) == 1
    assert "outcome=success" in admission[0]
    assert "mcp_statuses=pending>connected" in admission[0]
