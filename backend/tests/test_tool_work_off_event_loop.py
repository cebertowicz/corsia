"""Tool execution keeps its blocking work off the server event loop.

Each case runs a real tool path against a registered, branch-pinned repository,
so repository policy reads its database rows and runs Git exactly as it does in
production. Only the final process spawn is stubbed. Every process spawn,
filesystem call and SQLite checkout on the event-loop thread is a failure.
"""

from __future__ import annotations

import ast
import sqlite3
import subprocess
from pathlib import Path
from tests.shell_platform_helpers import use_mac_shell

from tests.project_ref_helpers import project_ref, select_workspace

import pytest

from tests.event_loop_blocking import blocking_work_on_event_loop

THREAD = "loop-thread"
TURN = "loop-turn"


def _git(*args: str) -> None:
    subprocess.run(["git", *args], check=True, capture_output=True, text=True)


def _pinned_repository(tmp_path: Path, monkeypatch, isolated_db) -> Path:
    """Register one branch-pinned repository under an isolated workspace."""
    import infra.config as config
    import infra.project_repo_policy as project_repo_policy
    from tools import sandbox_config

    workspace = (tmp_path / "workspace").resolve()
    repo = (tmp_path / "repo").resolve()
    _git("-c", "init.defaultRefFormat=files", "init", "-b", "main", str(repo))
    _git("-C", str(repo), "-c", "user.name=CORSIA Test", "-c",
         "user.email=test@corsia.local", "commit", "--allow-empty", "-m", "initial")
    (repo / "README.md").write_text("pinned\n", encoding="utf-8")
    project = workspace / "projects" / "p1"
    (project / "source").mkdir(parents=True)
    (project / "source" / "app").symlink_to(repo, target_is_directory=True)
    for module in (config, project_repo_policy, sandbox_config):
        monkeypatch.setattr(module, "WORKSPACE", workspace)
    select_workspace(monkeypatch, workspace)
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [workspace])
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RO", [])
    db = sqlite3.connect(isolated_db)
    db.execute(
        "INSERT INTO projects (id,name,path,created_at,updated_at) VALUES ('p1','P1',?,'t','t')",
        (project_ref("p1"),),
    )
    db.execute(
        "INSERT INTO project_repo_policies (project_id,repo_name,repo_path,pinned_branch,"
        "protect_base_checkout) VALUES ('p1','app',?,'main',1)",
        (str(repo),),
    )
    db.execute(
        "INSERT INTO threads (id,user_id,model,project_id,created_at,updated_at) "
        "VALUES (?,'loop-user','test/model','p1','t','t')",
        (THREAD,),
    )
    db.commit()
    db.close()
    policies = project_repo_policy.list_registered_repo_policies()
    assert [(p.repo_name, p.pinned_branch, p.enforcement_error) for p in policies] == [
        ("app", "main", None)
    ]
    return repo


@pytest.mark.asyncio
async def test_host_action_authorization_evaluates_repository_policy_off_the_loop(
    isolated_db, tmp_path, monkeypatch,
):
    from tools.filesystem_rw import ReadFileTool
    from tools.host_access_gate import authorize_host_action

    repo = _pinned_repository(tmp_path, monkeypatch, isolated_db)

    with blocking_work_on_event_loop(monkeypatch) as blocking:
        await authorize_host_action(
            thread_id=THREAD, project_id="p1", tool=ReadFileTool(),
            tool_name="read_file", params={"path": str(repo / "README.md")},
        )

    assert blocking == [], "\n".join(blocking)


@pytest.mark.asyncio
async def test_file_reads_run_off_the_loop(isolated_db, tmp_path, monkeypatch):
    from tools.filesystem_edit import ListDirTool
    from tools.filesystem_rw import ReadFileTool

    repo = _pinned_repository(tmp_path, monkeypatch, isolated_db)
    identity = {"_thread_id": THREAD, "_thread_project_id": "p1"}

    with blocking_work_on_event_loop(monkeypatch) as blocking:
        read = await ReadFileTool().execute(path=str(repo / "README.md"), **identity)
        listed = await ListDirTool().execute(path=str(repo), **identity)

    assert "pinned" in read
    assert "f README.md" in listed
    assert blocking == [], "\n".join(blocking)


@pytest.mark.asyncio
async def test_file_writes_resolve_their_path_off_the_loop(isolated_db, tmp_path, monkeypatch):
    """Path policy runs off the loop; the write itself stays with its result.

    A write that crossed an await would let a cancellation land after the file
    changed and before the tool returned its result, dropping that result.
    """
    from tools.filesystem_edit import EditFileTool
    from tools.filesystem_rw import WriteFileTool

    _pinned_repository(tmp_path, monkeypatch, isolated_db)
    workspace_file = tmp_path / "workspace" / "projects" / "p1" / ".threads" / THREAD / "notes.md"
    identity = {"_thread_id": THREAD, "_thread_project_id": "p1"}

    with blocking_work_on_event_loop(monkeypatch) as blocking:
        written = await WriteFileTool().execute(
            path=str(workspace_file), content="first\n", **identity,
        )
        edited = await EditFileTool().execute(
            path=str(workspace_file), old_string="first", new_string="second", **identity,
        )

    assert not written.startswith("Error"), written
    assert not edited.startswith("Error"), edited
    assert workspace_file.read_text(encoding="utf-8") == "second\n"
    before_effect = [
        entry for entry in blocking
        if "tools/filesystem_gate.py" in entry or "tools/host_access_gate.py" in entry
    ]
    assert before_effect == [], "\n".join(before_effect)
    assert all(
        "tools/filesystem_rw.py" in entry or "tools/filesystem_edit.py" in entry
        for entry in blocking
    ), "\n".join(blocking)


@pytest.mark.asyncio
async def test_shell_prepares_its_envelope_off_the_loop(isolated_db, tmp_path, monkeypatch):
    from core.turn_core import TurnIdentity
    from host_access import processes
    from tools import shell

    # This case asserts the Safehouse envelope; select it even on Linux hosts.
    use_mac_shell(monkeypatch)
    repo = _pinned_repository(tmp_path, monkeypatch, isolated_db)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_safehouse = bin_dir / "safehouse"
    fake_safehouse.write_text("#!/bin/sh\necho 'Agent Safehouse 0.11.1'\n", encoding="utf-8")
    fake_safehouse.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    spawned: list[tuple[str, ...]] = []

    async def spawn(*argv, **_kwargs):
        spawned.append(argv)
        return _FinishedProcess()

    monkeypatch.setattr(shell.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(processes, "_process_creation_fingerprint", lambda _pid: "fingerprint")
    # The stub process has no real group or descendants to inspect on the host.
    monkeypatch.setattr(processes.ProcessOwner, "_owned_group_exists", lambda _self, _record: False)
    monkeypatch.setattr(processes.ProcessOwner, "_owned_marker_processes", lambda _self, _marker, **_kwargs: ())
    monkeypatch.setattr(processes.PROCESS_OWNER, "process_dir", tmp_path / "processes")

    with blocking_work_on_event_loop(monkeypatch) as blocking:
        result = await shell.BashTool(working_dir=str(repo)).execute(
            "git status", _thread_id=THREAD, _thread_project_id="p1",
            _host_access_turn_identity=TurnIdentity(TURN, 1),
        )

    assert result == "clean", result
    assert spawned and spawned[0][0] == str(fake_safehouse.resolve())
    assert blocking == [], "\n".join(blocking)


class _FinishedProcess:
    """A process that already exited cleanly with fixed output."""

    pid = 424242
    returncode = 0

    async def communicate(self):
        return b"clean", b""

    async def wait(self):
        return 0


@pytest.mark.asyncio
async def test_harness_tool_result_persists_off_the_loop(isolated_db, monkeypatch):
    from core.turn_core import persist_turn_start
    from infra.database import get_db
    from infra.thread_driver import admit_input
    from subagents import harness_tool_bridge
    from subagents.child_thread import persist_assistant_step
    from tools.base import Tool
    from tools.registry import ToolRegistry

    class _Echo(Tool):
        name = "echo"
        description = "Return a fixed result."
        parameters = {"type": "object", "properties": {}}

        async def execute(self, **_kwargs):
            return "echoed"

    db = sqlite3.connect(isolated_db)
    db.execute(
        "INSERT INTO threads (id,user_id,model,created_at,updated_at) "
        "VALUES (?,'loop-user','test/model','t','t')",
        (THREAD,),
    )
    db.commit()
    db.close()
    connection = get_db()
    admission = admit_input(
        THREAD, role="user", content="go", intent="apply_now", message_id="loop-input",
        turn_id=TURN, boot_epoch="boot", admitted_at="t", db=connection,
    )
    assert admission.batch is not None
    identity = persist_turn_start(TURN, THREAD, "test/model", "go", db=connection)
    step_id = persist_assistant_step(
        THREAD, content="", tool_uses=[{"id": "call-1", "name": "echo", "arguments": {}}],
        turn_id=identity.turn_id, db=connection,
    )
    connection.commit()
    connection.close()
    registry = ToolRegistry()
    registry.register(_Echo())

    with blocking_work_on_event_loop(monkeypatch) as blocking:
        result = await harness_tool_bridge.execute_tool(
            registry, thread_id=THREAD, turn_identity=identity, invocation_id="invocation-1",
            provider_tool_call_id="call-1", assistant_step_id=step_id, name="echo", arguments={},
        )

    assert "echoed" in str(result)
    assert blocking == [], "\n".join(blocking)


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_fails", (False, True))
async def test_cancelled_envelope_preparation_removes_the_profile_it_wrote(
    tmp_path, monkeypatch, caplog, worker_fails,
):
    import asyncio
    import threading

    from infra import config
    from tools.shell_envelope import Envelope, prepare_execution_envelope

    monkeypatch.setattr(config, "STATE_ROOT", tmp_path)
    profiles = tmp_path / "runtime" / "shell-envelopes"
    building = threading.Event()
    release = threading.Event()

    def build_profile(*_args, **_kwargs):
        building.set()
        release.wait(5)
        if worker_fails:
            raise RuntimeError("policy read failed")
        return "(version 1)"

    envelope = Envelope(build_profile, lambda command, *_a, **_k: ["safehouse", "--", command])
    preparing = asyncio.ensure_future(prepare_execution_envelope("true", tmp_path, envelope))
    await asyncio.to_thread(building.wait, 5)
    preparing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await preparing
    assert list(profiles.glob("corsia-shell-envelope-*.sb"))
    release.set()

    for _ in range(200):
        if not list(profiles.glob("corsia-shell-envelope-*.sb")):
            break
        await asyncio.sleep(0.01)
    assert list(profiles.glob("corsia-shell-envelope-*.sb")) == []
    for _ in range(200):
        if not worker_fails or "after its caller was cancelled" in caplog.text:
            break
        await asyncio.sleep(0.01)
    assert ("after its caller was cancelled" in caplog.text) is worker_fails


def _runs_on_the_loop() -> bool:
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _record_profile_deletes(monkeypatch) -> list[tuple[str, bool]]:
    """Every sandbox profile or staged script input deleted, and whether that was on the loop."""
    deletes: list[tuple[str, bool]] = []
    original = Path.unlink

    def unlink(self, missing_ok=False):
        if self.name.startswith(("corsia-shell-envelope-", "corsia-controlled-git-", "rule-input-")):
            deletes.append((self.name.rsplit("-", 1)[0], _runs_on_the_loop()))
        return original(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    return deletes


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", (False, True))
async def test_a_command_deletes_its_sandbox_profile_off_the_loop(tmp_path, monkeypatch, cancelled):
    import asyncio
    from types import SimpleNamespace

    from host_access.processes import ForegroundProcessResult
    from infra import config
    from tools import shell_host_run
    from tools.shell_envelope import Envelope

    monkeypatch.setattr(config, "STATE_ROOT", tmp_path)
    deletes = _record_profile_deletes(monkeypatch)
    envelope = Envelope(lambda *_a, **_k: "(version 1)", lambda command, *_a, **_k: ["safehouse", "--", command])
    monkeypatch.setattr(shell_host_run, "execution_envelope_for_consumed_action", lambda *_a, **_k: envelope)

    async def recheck(*_args, **_kwargs):
        return None

    monkeypatch.setattr(shell_host_run.shell_sandbox, "recheck_after", recheck)
    running = asyncio.Event()

    class _Owner:
        async def spawn(self, *_args, **_kwargs):
            running.set()
            if cancelled:
                await asyncio.Event().wait()
            return ForegroundProcessResult(record=None, stdout=b"ok", stderr=b"", returncode=0)

    command = asyncio.ensure_future(shell_host_run._spawn(
        "true", tmp_path, None, owner=_Owner(), leased=False, thread_id=THREAD, turn_id=TURN,
        grant_policies=[], policies=[], agent_account=None, env={}, cwd_fd=None, timeout_seconds=5,
        background=False, long_call=SimpleNamespace(spawn_options={}), build_profile=lambda: "",
        build_argv=lambda: [], output_filter=None,
    ))
    await running.wait()
    if cancelled:
        command.cancel()
        with pytest.raises(asyncio.CancelledError):
            await command
    else:
        owned, _started = await command
        assert owned.stdout == b"ok"

    assert deletes == [("corsia-shell-envelope", False)]
    assert list((tmp_path / "runtime" / "shell-envelopes").glob("corsia-shell-envelope-*.sb")) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", (False, True))
async def test_a_script_deletes_its_staged_input_off_the_loop(tmp_path, monkeypatch, fails):
    from automation import script_sandbox

    deletes = _record_profile_deletes(monkeypatch)
    staged: list[bytes] = []

    async def ready():
        return None

    async def run(*args):
        staged.append(args[5].read_bytes())
        if fails:
            raise script_sandbox.ScriptSandboxError("the run failed")

    monkeypatch.setattr(script_sandbox, "_checked_environment", ready)
    monkeypatch.setattr(script_sandbox, "corsia_temp_root_for_bind", lambda _thread: tmp_path)
    monkeypatch.setattr(script_sandbox, "_run", run)
    script = script_sandbox.run_script(
        THREAD, None, tmp_path / "script", run_id="run", timeout_seconds=5, stdin=b"{}",
    )
    if fails:
        with pytest.raises(script_sandbox.ScriptSandboxError, match="the run failed"):
            await script
    else:
        await script

    assert staged == [b"{}"]
    assert deletes == [("rule-input", False)]
    assert list(tmp_path.iterdir()) == []


def _stageable_script(tmp_path, monkeypatch):
    """``run_script`` with stdin, its temp root in ``tmp_path`` and no real run."""
    from automation import script_sandbox

    async def ready():
        return None

    async def run(*_args):
        return None

    monkeypatch.setattr(script_sandbox, "_checked_environment", ready)
    monkeypatch.setattr(script_sandbox, "corsia_temp_root_for_bind", lambda _thread: tmp_path)
    monkeypatch.setattr(script_sandbox, "_run", run)
    return script_sandbox, script_sandbox.run_script(
        THREAD, None, tmp_path / "script", run_id="run", timeout_seconds=5, stdin=b"{}",
    )


@pytest.mark.asyncio
async def test_a_script_stages_its_input_off_the_loop(tmp_path, monkeypatch):
    script_sandbox, script = _stageable_script(tmp_path, monkeypatch)
    calls: list[tuple[str, bool]] = []
    create, reopen = script_sandbox.tempfile.mkstemp, script_sandbox.os.fdopen

    def mkstemp(*args, **kwargs):
        calls.append(("create", _runs_on_the_loop()))
        return create(*args, **kwargs)

    def fdopen(*args, **kwargs):
        calls.append(("write", _runs_on_the_loop()))
        return reopen(*args, **kwargs)

    monkeypatch.setattr(script_sandbox.tempfile, "mkstemp", mkstemp)
    monkeypatch.setattr(script_sandbox.os, "fdopen", fdopen)

    await script

    assert calls == [("create", False), ("write", False)]


@pytest.mark.asyncio
async def test_a_cancel_while_input_is_staged_leaves_no_file(tmp_path, monkeypatch):
    import asyncio
    import threading

    script_sandbox, script = _stageable_script(tmp_path, monkeypatch)
    loop = asyncio.get_running_loop()
    staging = asyncio.Event()
    release = threading.Event()
    create = script_sandbox.tempfile.mkstemp

    def mkstemp(*args, **kwargs):
        loop.call_soon_threadsafe(staging.set)
        release.wait(30)  # hang guard; the file is created only after the cancel
        return create(*args, **kwargs)

    monkeypatch.setattr(script_sandbox.tempfile, "mkstemp", mkstemp)
    running = asyncio.ensure_future(script)
    await asyncio.wait_for(staging.wait(), 30)
    running.cancel()
    await asyncio.sleep(0)  # deliver the cancel while the worker is still held
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await running
    await loop.shutdown_default_executor()  # no worker is left that could still create it

    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ("create", "write"))
async def test_a_script_input_that_cannot_be_staged_fails_as_before(tmp_path, monkeypatch, step):
    script_sandbox, script = _stageable_script(tmp_path, monkeypatch)

    def refuse(*_args, **_kwargs):
        raise OSError("disk full")

    if step == "create":
        monkeypatch.setattr(script_sandbox.tempfile, "mkstemp", refuse)
        expected, message = script_sandbox.ScriptSandboxError, "the event input could not be staged: disk full"
    else:
        monkeypatch.setattr(script_sandbox.os, "fdopen", refuse)
        expected, message = OSError, "disk full"

    with pytest.raises(expected, match=message):
        await script

    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_a_changed_artifact_is_announced_off_the_loop(isolated_db, monkeypatch):
    """The notice reads who follows the artifact, so a stalled disk must not hold the loop for it."""
    from registry import observation_result, observer, service

    notices: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        service, "notify_changed", lambda artifact: notices.append((artifact["external_id"], _runs_on_the_loop())),
    )
    changed = observation_result.ObservationResult(artifact={"external_id": "doc.md"})
    monkeypatch.setattr(observer, "observe_record", lambda *_args, **_kwargs: changed)

    await observation_result.observe_settled_tool_result(THREAD, "saved", {"name": "write_file"})

    assert notices == [("doc.md", False)]


@pytest.mark.asyncio
async def test_a_wake_for_a_busy_agent_reads_its_turn_off_the_loop(isolated_db, monkeypatch):
    """Each wake of an agent that is mid-turn makes this read, so a stalled disk must not hold the loop for it."""
    from infra import database, thread_execution

    reads: list[bool] = []
    original = database.get_db

    def get_db(*args, **kwargs):
        reads.append(_runs_on_the_loop())
        return original(*args, **kwargs)

    monkeypatch.setattr(database, "get_db", get_db)

    await thread_execution._request_active_boundary(THREAD)

    assert reads == [False]


def _artifact_notices_on_the_loop(source: str) -> list[int]:
    """Lines where an ``async def`` itself calls the registry's notice instead of handing it to a worker."""
    tree = ast.parse(source)
    direct = {
        alias.asname or alias.name
        for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("registry")
        for alias in node.names if alias.name in {"notify_changed", "notify_cc_session"}
    }
    lines: list[int] = []

    def visit(node: ast.AST, on_loop: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Call) and on_loop:
                name = ast.unparse(child.func)
                if name in direct or name in {"service.notify_changed", "registry_service.notify_changed"}:
                    lines.append(child.lineno)
            nested = isinstance(child, (ast.FunctionDef, ast.Lambda))
            visit(child, isinstance(child, ast.AsyncFunctionDef) or (on_loop and not nested))

    visit(tree, False)
    return lines


def test_no_coroutine_announces_a_changed_artifact_itself():
    """Every notice reads who follows the artifact, so a coroutine hands it to a worker.

    This sees only a notice an ``async def`` sends itself, not one sent by a plain function it calls.
    """
    backend = Path(__file__).resolve().parents[1]
    assert _artifact_notices_on_the_loop("async def f():\n    service.notify_changed(row)\n") == [2]
    found = {
        str(path.relative_to(backend)): lines
        for path in backend.rglob("*.py")
        if "tests" not in path.relative_to(backend).parts and "notify_c" in (source := path.read_text())
        and (lines := _artifact_notices_on_the_loop(source))
    }
    assert found == {}
