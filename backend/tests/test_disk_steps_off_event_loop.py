"""Small file writes and deletes around a command, script or fork run off the event loop.

``blocking_work_on_event_loop`` leaves single deletes out, so these cases record ``os.unlink`` themselves.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.checkpoint_fork_kind import CHECKPOINT_KIND
from core.checkpoint_types import CheckpointProviderForkRequest
from history.types import HistoryBoundary
from llm.resolution import ExecutionTarget
from native_checkpoint_fixtures import seed_vendor_checkpoint_thread
from tests.event_loop_blocking import blocking_work_on_event_loop
from vendor_account_fixtures import default_home, default_receipt


def _on_the_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@pytest.fixture
def deletes(tmp_path, monkeypatch) -> list[tuple[str, bool]]:
    """Each file deleted below ``tmp_path``, and whether that was on the loop."""
    seen: list[tuple[str, bool]] = []
    original = os.unlink

    def unlink(path, *args, **kwargs):
        if Path(os.fspath(path)).is_relative_to(tmp_path):
            seen.append((Path(path).name, _on_the_loop()))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)
    return seen


def _owner(tmp_path):
    from host_access.processes import ProcessOwner

    return ProcessOwner(runtime_dir=tmp_path, term_grace_seconds=0.1, kill_grace_seconds=1.0,
                        prune_settled_at=1, max_log_bytes=512)


def _run(owner):
    return owner.spawn([sys.executable, "-c", "print('done')"], thread_id="thread-a", turn_id="turn-a",
                       cwd=Path.cwd(), env=os.environ, timeout_seconds=20.0, background=False)


async def test_a_finished_commands_log_is_deleted_off_the_loop(tmp_path, deletes):
    owner = _owner(tmp_path)
    try:
        first = await _run(owner)
        second = await _run(owner)
    finally:
        await owner.shutdown()

    assert (first.record.log_path.name, False) in deletes
    assert [name for name, on_loop in deletes if on_loop] == []
    assert not first.record.log_path.exists()
    assert second.record.log_path.read_bytes() == b"done\n"


async def test_a_cancelled_command_still_gets_its_log_and_its_finished_record(tmp_path, monkeypatch):
    from host_access import foreground_log

    writing, release = threading.Event(), threading.Event()
    original = foreground_log.write_foreground_log

    def slow_write(*args, **kwargs):
        writing.set()
        assert release.wait(20)
        return original(*args, **kwargs)

    monkeypatch.setattr(foreground_log, "write_foreground_log", slow_write)
    owner = _owner(tmp_path)
    try:
        command = asyncio.ensure_future(_run(owner))
        assert await asyncio.to_thread(writing.wait, 20)
        command.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await command
        (runtime,) = owner._runtimes.values()
        assert runtime.record.terminal_state == "exited"
        assert runtime.record.log_path.read_bytes() == b"done\n"
    finally:
        release.set()
        await owner.shutdown()


async def test_a_timed_out_commands_log_is_written_before_its_record_can_go(tmp_path, monkeypatch):
    from host_access import foreground_log

    writing, release = threading.Event(), threading.Event()
    original = foreground_log.write_foreground_log

    def slow_write(*args, **kwargs):
        writing.set()
        assert release.wait(20)
        return original(*args, **kwargs)

    owner = _owner(tmp_path)
    monkeypatch.setattr(foreground_log, "write_foreground_log", slow_write)
    try:
        command = asyncio.ensure_future(owner.spawn(
            [sys.executable, "-c", "import time; time.sleep(60)"], thread_id="thread-a", turn_id="turn-a",
            cwd=Path.cwd(), env=os.environ, timeout_seconds=0.2, background=False,
        ))
        assert await asyncio.to_thread(writing.wait, 20)
        (runtime,) = owner._runtimes.values()
        assert runtime.record.terminal_state != "running"
        assert owner._prune_terminal_records() == []
        release.set()
        result = await command
        assert result.timed_out and result.record.log_path.exists()
        assert owner._prune_terminal_records() == [result.record.log_path]
    finally:
        release.set()
        await owner.shutdown()


@pytest.mark.parametrize("cancelled", [True, False])
async def test_a_failed_log_write_never_hides_a_cancel(tmp_path, monkeypatch, cancelled):
    from host_access import foreground_log

    writing, release = threading.Event(), threading.Event()

    def full_disk(*_args, **_kwargs):
        writing.set()
        assert release.wait(20)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(foreground_log, "write_foreground_log", full_disk)
    owner = _owner(tmp_path)
    try:
        command = asyncio.ensure_future(_run(owner))
        assert await asyncio.to_thread(writing.wait, 20)
        if cancelled:
            command.cancel()
            await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError if cancelled else OSError):
            await command
    finally:
        release.set()
        await owner.shutdown()


async def test_a_failed_log_write_still_ends_the_command_record(tmp_path, monkeypatch):
    from host_access import foreground_log

    def full_disk(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(foreground_log, "write_foreground_log", full_disk)
    owner = _owner(tmp_path)
    try:
        with pytest.raises(OSError):
            await _run(owner)
        # Checked before shutdown: shutdown also settles outstanding records.
        (runtime,) = owner._runtimes.values()
        assert runtime.record.terminal_state == "exited"
    finally:
        await owner.shutdown()


async def test_a_failed_log_write_still_stops_a_child_the_command_left(tmp_path, monkeypatch):
    import psutil

    from host_access import foreground_log

    def full_disk(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(foreground_log, "write_foreground_log", full_disk)
    pid_file = tmp_path / "child.pid"
    owner = _owner(tmp_path)
    try:
        with pytest.raises(RuntimeError, match="No space left on device.*background work.*was stopped"):
            await owner.spawn(
                [sys.executable, "-c",
                 "import subprocess, sys\n"
                 "child = subprocess.Popen(\n"
                 "    [sys.executable, '-c', 'import time; time.sleep(300)'],\n"
                 "    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                 "with open(sys.argv[1], 'w') as pid_file:\n"
                 "    pid_file.write(str(child.pid))\n",
                 str(pid_file)],
                thread_id="thread-a", turn_id="turn-a",
                cwd=Path.cwd(), env=os.environ, timeout_seconds=20.0, background=False)
        # Checked before shutdown: shutdown also settles outstanding records.
        (runtime,) = owner._runtimes.values()
        assert runtime.record.terminal_state == "undeclared_background_stopped"
        child_pid = int(pid_file.read_text())
        deadline = asyncio.get_running_loop().time() + 5
        while psutil.pid_exists(child_pid) and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.05)
        assert not psutil.pid_exists(child_pid)
    finally:
        await owner.shutdown()


async def test_a_failed_log_write_and_failed_finish_return_finishs_error(tmp_path, monkeypatch):
    from host_access import foreground_log, processes

    def full_disk(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    async def failed_finish(_self, runtime):
        raise RuntimeError("cleanup failed") from PermissionError("process list refused")

    monkeypatch.setattr(foreground_log, "write_foreground_log", full_disk)
    monkeypatch.setattr(processes.ProcessOwner, "_finish_normal_foreground", failed_finish)
    owner = _owner(tmp_path)
    try:
        with pytest.raises(RuntimeError) as caught:
            await _run(owner)
        assert isinstance(caught.value.__cause__, PermissionError)
        assert "No space left on device" in "".join(caught.value.__notes__)
    finally:
        await owner.shutdown()


def test_a_log_lines_relative_file_name_survives_a_missing_working_folder(monkeypatch):
    from infra.otel_logs import capture

    def gone():
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(os, "getcwd", gone)

    assert capture._relative_path("folder/<string>") == "<string>"


def test_naming_a_log_lines_file_never_reads_the_disk(monkeypatch):
    from infra.otel_logs import capture

    looked: list[str] = []
    original = os.lstat
    monkeypatch.setattr(os, "lstat", lambda path, **kwargs: looked.append(str(path)) or original(path, **kwargs))

    assert capture._relative_path(__file__) == "backend/tests/test_disk_steps_off_event_loop.py"
    assert capture._relative_path("/elsewhere/module.py") == "module.py"
    assert looked == []


async def test_a_scripts_client_is_installed_and_removed_off_the_loop(tmp_path, monkeypatch):
    from contextlib import AsyncExitStack

    from automation import script_clients

    monkeypatch.setattr(script_clients, "corsia_temp_root_for_bind", lambda _thread: tmp_path)
    with blocking_work_on_event_loop(monkeypatch) as blocking:
        async with AsyncExitStack() as stack:
            folder = await script_clients.install_client(stack, "owner", "command-client-")
            installed = (folder / "corsia").exists()

    assert installed and not folder.exists()
    assert blocking == [], "\n".join(blocking)


async def test_a_run_cancelled_while_its_client_is_written_leaves_nothing_behind(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager

    from automation import script_clients

    channel: list[str] = []

    @asynccontextmanager
    async def github_channel(*_args, **_kwargs):
        channel.append("open")
        try:
            yield tmp_path / "socket"
        finally:
            channel.append("closed")

    loop, writing, finish = asyncio.get_running_loop(), asyncio.Event(), threading.Event()
    write_client = script_clients._write_client

    def slow_write(*args):
        folder = write_client(*args)
        loop.call_soon_threadsafe(writing.set)
        assert finish.wait(10)
        return folder

    async def run():
        async with script_clients._legacy_github_client("owner", "run", None, "owner/repo"):
            raise AssertionError("the run started")

    monkeypatch.setattr(script_clients, "corsia_temp_root_for_bind", lambda _thread: tmp_path)
    monkeypatch.setattr(script_clients, "github_channel", github_channel)
    monkeypatch.setattr(script_clients, "_write_client", slow_write)
    task = asyncio.create_task(run())
    await asyncio.wait_for(writing.wait(), 10)
    task.cancel()
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert channel == ["open", "closed"]
    assert list(tmp_path.iterdir()) == []


@pytest.fixture
def claude_target(isolated_db, signed_in_defaults) -> ExecutionTarget:
    target = ExecutionTarget(
        catalog_id="catalog-claude-code", harness="claude-code", provider="claude-code", backend="harness",
        transport_model="model-claude-code", expected_reported_model="reported-claude-code", context_window=262_144,
        available=True, availability_reason=None, display_name="claude-code", supports_reasoning=True,
        preserve_thinking_default=True,
    )
    seed_vendor_checkpoint_thread([target])
    return target


@pytest.mark.parametrize("cancelled", (False, True))
async def test_a_warm_forks_own_files_are_made_and_deleted_off_the_loop(
    claude_target, tmp_path, monkeypatch, deletes, cancelled,
):
    from core import fork_cc
    from subagents import cc_runtime_helpers
    from subagents.cc_invocation import ClaudeInvocation

    transcript = tmp_path / "source.jsonl"
    transcript.write_text('{"type":"user"}\n')
    seed = tmp_path / "restored-seed.txt"

    def write_seed(_thread_id, text):
        seed.write_text(text)
        return str(seed)

    monkeypatch.setattr(cc_runtime_helpers, "_write_seed_file", write_seed)
    source = fork_cc.CCWarmSource(
        "thread-1", HistoryBoundary("thread-1", 4, 91, "message-91"), "source-session", str(transcript),
        transcript.stat().st_size, hashlib.sha256(transcript.read_bytes()).hexdigest(),
        ClaudeInvocation(binary="claude", permission_mode="bypassPermissions", session_id="source-session",
                         working_dir=str(tmp_path), model="sonnet", effort="high"),
        default_home("claude-code"), restored_seed_text="seed",
        vendor_account_receipt=default_receipt("claude-code"),
    )
    launched = asyncio.Event()
    copies: list[Path] = []

    async def spawn(argv, *, cwd, env):
        copies.append(transcript.with_name(f"{argv[argv.index('--resume') + 1]}.jsonl"))
        assert copies[0].read_bytes() == transcript.read_bytes() and seed.exists()
        launched.set()
        if cancelled:
            await asyncio.Event().wait()
        raise RuntimeError("the launch stops here")

    monkeypatch.setattr(fork_cc, "_spawn_process", spawn)
    request = CheckpointProviderForkRequest(
        fork_id="checkpoint-1", thread_id="thread-1", target=claude_target, instruction="Write it.",
        cold_source=None, reasoning_effort=None, working_dir=str(tmp_path), binary="claude", warm_source=source,
    )
    with blocking_work_on_event_loop(monkeypatch) as blocking:
        fork = asyncio.ensure_future(fork_cc.invoke_fork(request, asyncio.Event(), kind=CHECKPOINT_KIND))
        await asyncio.wait({fork, asyncio.ensure_future(launched.wait())}, return_when=asyncio.FIRST_COMPLETED)
        if cancelled:
            fork.cancel()
        with pytest.raises(asyncio.CancelledError if cancelled else RuntimeError):
            await fork

    assert [entry for entry in blocking if "_snapshot" in entry or "_warm_files" in entry] == []
    assert deletes == [(seed.name, False), (copies[0].name, False)]
    assert not seed.exists() and not copies[0].exists()


async def test_a_closed_launchs_files_are_deleted_off_the_loop_and_count_as_gone_at_once(tmp_path, deletes):
    from subagents.cc_runtime_quiescence import cleanup_ephemeral_live, launch_file_present

    seed, config = tmp_path / "seed.txt", tmp_path / "tools.json"
    for path in (seed, config):
        path.write_text("{}")
    assert launch_file_present(str(seed)) and launch_file_present(str(config))

    cleanup_ephemeral_live(SimpleNamespace(
        session=SimpleNamespace(mcp_config=str(config)), tool_config="", tool_registry=object(), seed_file=str(seed),
    ))
    assert not launch_file_present(str(seed)) and not launch_file_present(str(config))

    async with asyncio.timeout(20):
        while seed.exists() or config.exists():
            await asyncio.sleep(0.01)
    assert sorted(deletes) == [(seed.name, False), (config.name, False)]
