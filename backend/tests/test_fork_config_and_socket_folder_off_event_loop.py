"""The fork tool-config file, and a script run's socket folder, are made and removed off the event loop.

Method follows test_settlement_reads_off_event_loop.py and test_cc_transcript_install_offload.py:
thread identity and events; no sleep as the assertion and no millisecond budget.
"""

from __future__ import annotations

import asyncio
import dataclasses
import tempfile
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import pytest


def _runs_on_the_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@dataclasses.dataclass
class _Request:
    """The fields ``bind_bridge`` reads: a registry is set so no agent is built."""

    thread_id: str
    fork_id: str
    working_dir: str
    tool_registry: object = None
    mcp_config: object = None


# --- place 1: the fork's tool-config file (core/fork_cc_bridge.bind_bridge) ---


@pytest.mark.asyncio
async def test_config_write_and_delete_run_off_the_event_loop(monkeypatch):
    from core import fork_cc_bridge
    from subagents import harness_tool_bridge

    writes: list[bool] = []
    deletes: list[bool] = []
    real_write = harness_tool_bridge.write_cc_mcp_config
    real_unlink = Path.unlink

    def spy_write(**kwargs):
        writes.append(_runs_on_the_loop())
        return real_write(**kwargs)

    def spy_unlink(self, missing_ok=False):
        deletes.append(_runs_on_the_loop())
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(harness_tool_bridge, "write_cc_mcp_config", spy_write)
    monkeypatch.setattr(Path, "unlink", spy_unlink)
    request = _Request(
        thread_id="thread-1", fork_id="fork-offloop-1",
        working_dir="/work/project", tool_registry=object(),
    )

    async with fork_cc_bridge.bind_bridge(request, "kind", asyncio.Event()) as (configured, handle):
        config = Path(configured.mcp_config)
        assert config.is_file()
        assert handle.tool_token

    assert writes == [False]
    assert deletes == [False]
    assert not config.exists()
    assert request.fork_id not in fork_cc_bridge.handles


@pytest.mark.asyncio
async def test_cancel_during_config_write_leaves_no_file_token_or_handle(monkeypatch):
    from core import fork_cc_bridge
    from subagents import harness_tool_bridge

    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    real_write = harness_tool_bridge.write_cc_mcp_config
    request = _Request(
        thread_id="thread-1", fork_id="fork-offloop-2",
        working_dir="/work/project", tool_registry=object(),
    )
    seen: list = []
    written: list[str] = []

    def held_write(**kwargs):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(30), "hang guard: the test never released the write"
        written.append(real_write(**kwargs))
        return written[-1]

    monkeypatch.setattr(harness_tool_bridge, "write_cc_mcp_config", held_write)

    async def _bind():
        async with fork_cc_bridge.bind_bridge(request, "kind", asyncio.Event()):
            seen.append("body")

    task = asyncio.create_task(_bind())
    try:
        await asyncio.wait_for(entered.wait(), 30)
        handle = fork_cc_bridge.handles[request.fork_id]
        # What other code can observe during the new wait: a registered handle with its
        # token set while its file is not written yet.
        assert handle.tool_token
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()  # the cancel waits for the held job instead of losing it
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 30)

    assert not seen
    assert handle.tool_token == ""
    assert handle.tool_executor is None
    assert request.fork_id not in fork_cc_bridge.handles
    # This fork's own file, by the path its write returned: the folder is shared, and other
    # tests leave their config files in it.
    assert len(written) == 1
    assert not Path(written[0]).exists()


@pytest.mark.asyncio
async def test_a_raising_body_still_deletes_the_config_file():
    from core import fork_cc_bridge

    request = _Request(
        thread_id="thread-1", fork_id="fork-offloop-3",
        working_dir="/work/project", tool_registry=object(),
    )
    with pytest.raises(RuntimeError):
        async with fork_cc_bridge.bind_bridge(request, "kind", asyncio.Event()) as (configured, _handle):
            config = Path(configured.mcp_config)
            assert config.is_file()
            raise RuntimeError("body failed")
    assert not config.exists()
    assert request.fork_id not in fork_cc_bridge.handles


@pytest.mark.asyncio
async def test_cancel_during_config_delete_still_removes_the_handle(monkeypatch):
    from core import fork_cc_bridge

    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    real_unlink = Path.unlink
    request = _Request(
        thread_id="thread-1", fork_id="fork-offloop-4",
        working_dir="/work/project", tool_registry=object(),
    )
    seen: list = []

    def held_unlink(self, missing_ok=False):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(30), "hang guard: the test never released the delete"
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", held_unlink)

    async def _bind():
        async with fork_cc_bridge.bind_bridge(request, "kind", asyncio.Event()) as (configured, _handle):
            seen.append((Path(configured.mcp_config), fork_cc_bridge.handles[request.fork_id]))

    task = asyncio.create_task(_bind())
    try:
        # The body exits normally, so the finally's delete is what the cancel meets.
        await asyncio.wait_for(entered.wait(), 30)
        config, handle = seen[0]
        assert config.is_file()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()  # the cancel waits for the held delete instead of losing it
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 30)

    assert not config.exists()
    assert handle.tool_token == ""
    assert request.fork_id not in fork_cc_bridge.handles


# --- place 2: a script run's private socket folder (automation/script_clients) ---


def _stub_channels(monkeypatch):
    from automation import script_clients

    @asynccontextmanager
    async def fake_channel(*args, **kwargs):
        yield

    monkeypatch.setattr(script_clients, "tool_channel", fake_channel)
    monkeypatch.setattr(script_clients, "github_proxy", fake_channel)


@pytest.mark.asyncio
async def test_socket_folder_creation_and_removal_run_off_the_event_loop(tmp_path, monkeypatch):
    from automation import script_clients
    from connections.github_agent import AgentAccountView

    enters: list[bool] = []
    exits: list[bool] = []
    real_directory = tempfile.TemporaryDirectory

    class SpyDirectory(tempfile.TemporaryDirectory):
        """Records the thread each filesystem step of one temporary folder runs on."""

        def __enter__(self):
            enters.append(_runs_on_the_loop())
            return super().__enter__()

        def __exit__(self, *exc_info):
            exits.append(_runs_on_the_loop())
            return super().__exit__(*exc_info)

    monkeypatch.setattr(tempfile, "TemporaryDirectory", SpyDirectory)
    monkeypatch.setattr(script_clients, "corsia_temp_root", lambda: tmp_path)
    monkeypatch.setattr(script_clients, "corsia_temp_root_for_bind", lambda thread_id: tmp_path)
    _stub_channels(monkeypatch)

    folders: list[Path] = []
    async with script_clients._authenticated_client("owner", AgentAccountView("needs_auth")) as (sockets, *_rest):
        folders.append(sockets)
        assert sockets.is_dir()

    # The socket folder, then the corsia client folder; the client folder's removal runs
    # before the socket folder's, last in, first out. None of it touches the loop.
    assert enters == [False, False]
    assert exits == [False, False]
    assert not folders[0].exists()


@pytest.mark.asyncio
async def test_cancel_during_socket_folder_creation_leaves_no_folder(tmp_path, monkeypatch):
    from automation import script_clients
    from connections.github_agent import AgentAccountView

    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()

    def held_root():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(30), "hang guard: the test never released the root"
        return tmp_path

    monkeypatch.setattr(script_clients, "corsia_temp_root", held_root)
    monkeypatch.setattr(script_clients, "corsia_temp_root_for_bind", lambda thread_id: tmp_path)
    _stub_channels(monkeypatch)
    seen: list[Path] = []

    async def _run():
        async with script_clients._authenticated_client("owner", AgentAccountView("needs_auth")) as (sockets, *_rest):
            seen.append(sockets)

    task = asyncio.create_task(_run())
    try:
        await asyncio.wait_for(entered.wait(), 30)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()  # the cancel waits for the held job instead of losing it
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 30)

    assert not seen
    assert not list(tmp_path.glob("r*"))


@pytest.mark.asyncio
async def test_a_raising_body_still_removes_the_socket_folder(tmp_path, monkeypatch):
    from automation import script_clients
    from connections.github_agent import AgentAccountView

    monkeypatch.setattr(script_clients, "corsia_temp_root", lambda: tmp_path)
    monkeypatch.setattr(script_clients, "corsia_temp_root_for_bind", lambda thread_id: tmp_path)
    _stub_channels(monkeypatch)
    folders: list[Path] = []

    with pytest.raises(RuntimeError):
        async with script_clients._authenticated_client("owner", AgentAccountView("needs_auth")) as (sockets, *_rest):
            folders.append(sockets)
            assert sockets.is_dir()
            raise RuntimeError("body failed")
    assert not folders[0].exists()