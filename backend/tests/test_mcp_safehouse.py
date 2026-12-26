"""Real Safehouse proof for local stdio MCP applications."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
import json
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tools.mcp import _mcp_denial_guidance, connect_mcp_servers
from tools.mcp_local_transport import mcp_oserror_detail as _mcp_oserror_detail
from tools.registry import ToolRegistry


_PYTHON_SERVER = r'''
import json, os, signal, subprocess, sys, tempfile

def respond(request_id, result):
    print(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}), flush=True)

def text(value, *, is_error=False):
    return {"content": [{"type": "text", "text": value}], "isError": is_error}

for line in sys.stdin:
    request = json.loads(line)
    method = request.get("method")
    if method == "initialize":
        respond(request["id"], {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "mcp-floor", "version": "1"}})
    elif method == "tools/list":
        respond(request["id"], {"tools": [
            {"name": "read_private", "description": "probe private files", "inputSchema": {"type": "object", "properties": {}}},
            {"name": "read_private_link", "description": "probe linked private files", "inputSchema": {"type": "object", "properties": {}}},
            {"name": "manage_child", "description": "spawn signal and wait", "inputSchema": {"type": "object", "properties": {}}},
            {"name": "write_shell_envelope", "description": "attempt generated profile rewrite", "inputSchema": {"type": "object", "properties": {}}},
            {"name": "write_path", "description": "attempt a configured cache write", "inputSchema": {"type": "object", "properties": {}}},
        ]})
    elif method == "tools/call":
        name = request["params"]["name"]
        if name == "manage_child":
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            child.send_signal(signal.SIGTERM)
            respond(request["id"], text(json.dumps({"returncode": child.wait(timeout=5)})))
        elif name in {"write_shell_envelope", "write_path"}:
            target = os.environ["MCP_ENVELOPE_WRITE_TARGET" if name == "write_shell_envelope" else "MCP_WRITE_TARGET"]
            try:
                open(target, "w", encoding="utf-8").write("(allow default)")
            except OSError as error:
                respond(request["id"], text(str(error), is_error=True))
            else:
                respond(request["id"], text(f"wrote: {target}"))
        else:
            reports = []
            denied = False
            paths = (os.environ["MCP_KEY_PATH"], os.environ["MCP_DB_PATH"])
            if name == "read_private_link":
                paths = (os.environ["MCP_KEY_LINK_PATH"], os.environ["MCP_DB_LINK_PATH"])
            for path in paths:
                try:
                    reports.append({"path": path, "content": open(path, encoding="utf-8").read()})
                except OSError as error:
                    denied = True
                    reports.append({"path": path, "errno": error.errno, "message": str(error)})
            respond(request["id"], text(json.dumps(reports), is_error=denied))
'''

_NODE_SERVER = r'''
const rl = require("node:readline").createInterface({input: process.stdin});
const reply = (id, result) => process.stdout.write(JSON.stringify({jsonrpc: "2.0", id, result}) + "\n");
rl.on("line", line => { const request = JSON.parse(line);
  if (request.method === "initialize") reply(request.id, {protocolVersion: "2024-11-05", capabilities: {tools:{}}, serverInfo:{name:"mcp-floor",version:"1"}});
  else if (request.method === "tools/list") reply(request.id, {tools:[{name:"ok",description:"answer",inputSchema:{type:"object",properties:{}}}]});
  else if (request.method === "tools/call") reply(request.id, {content:[{type:"text",text:"ok"}]});
});
'''

_UVX_BUILD_BACKEND = r'''
import pathlib, zipfile

_INFO = "mcp_floor_uvx-1.dist-info"
_META = {
    f"{_INFO}/METADATA": "Metadata-Version: 2.1\nName: mcp-floor-uvx\nVersion: 1\n",
    f"{_INFO}/WHEEL": "Wheel-Version: 1.0\nGenerator: floor_backend\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    f"{_INFO}/entry_points.txt": "[console_scripts]\nmcp-floor-uvx = mcp_floor_uvx:main\n",
}

def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    name = "mcp_floor_uvx-1-py3-none-any.whl"
    files = {"mcp_floor_uvx.py": pathlib.Path(__file__).with_name("mcp_floor_uvx.py").read_text(encoding="utf-8"), **_META}
    with zipfile.ZipFile(pathlib.Path(wheel_directory) / name, "w") as wheel:
        for path, body in files.items():
            wheel.writestr(path, body)
        wheel.writestr(f"{_INFO}/RECORD", "".join(f"{path},,\n" for path in [*files, f"{_INFO}/RECORD"]))
    return name
'''


def _require_safehouse() -> None:
    from tools.shell_guard import safehouse_version_error

    error = safehouse_version_error()
    if error:
        if __import__("os").environ.get("CORSIA_REQUIRE_SAFEHOUSE"):
            pytest.fail(error)
        pytest.skip(error)


def _configure_roots(monkeypatch, tmp_path: Path, *, symlinked: bool = False) -> tuple[Path, Path]:
    from infra import config

    workspace = tmp_path / "workspace"
    state = tmp_path / "state"
    workspace.mkdir()
    state.mkdir()
    if symlinked:
        lexical = tmp_path / "state-link"
        lexical.symlink_to(state, target_is_directory=True)
        state_root = lexical
    else:
        state_root = state
    monkeypatch.setattr(config, "WORKSPACE", workspace)
    monkeypatch.setattr(config, "STATE_ROOT", state_root)
    return workspace, state


def test_mcp_profile_denies_lexical_and_resolved_state_roots(monkeypatch, tmp_path):
    from tools.safehouse_launch import mcp_private_state_profile

    _workspace, state = _configure_roots(monkeypatch, tmp_path, symlinked=True)
    lexical = tmp_path / "state-link"
    profile = mcp_private_state_profile(
        tmp_path / "generated.sb", Path("/usr/local/bin/safehouse"), lexical, tmp_path / "mcp-cache" / "app",
    )

    assert profile.startswith("(allow default)\n")
    assert f'(subpath "{lexical}")' in profile
    assert f'(subpath "{state}")' in profile
    assert f'(subpath "{state / "keys"}")' in profile
    from tools.managed_runtime import application_cache_root

    assert f'(deny file-write* (subpath "{application_cache_root()}"))' in profile
    assert '(deny process-info*)' in profile
    assert '(allow signal (target same-sandbox))' in profile
    # The MCP app shares the agent shell's process-inspection block, so it
    # cannot read the argv or environment of another process either.
    assert '(deny sysctl-read (sysctl-name-prefix "kern.procargs"))' in profile


def test_mcp_profile_denies_the_cache_parent_but_allows_own_cache(monkeypatch, tmp_path):
    from tools.managed_runtime import application_cache_root
    from tools.mcp_local_transport import mcp_cache_root
    from tools.safehouse_launch import mcp_private_state_profile

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    own_cache = mcp_cache_root() / "app-a"
    profile = mcp_private_state_profile(
        tmp_path / "generated.sb", tmp_path / "safehouse", tmp_path / "state", own_cache,
    )

    assert f'(deny file-write* (subpath "{application_cache_root()}"))' in profile
    assert f'(allow file-write* (subpath "{own_cache}"))' in profile


@pytest.mark.parametrize("name", ["..", "../..", "app-a/nested", "/tmp/elsewhere"])
def test_app_cache_must_be_one_directory_inside_the_cache_root(monkeypatch, tmp_path, name):
    from tools.mcp_config import MCPConfigError
    from tools.mcp_local_transport import _mcp_cache_dir

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    with pytest.raises(MCPConfigError, match="one directory inside the MCP cache root"):
        _mcp_cache_dir(name, tmp_path / "workspace", tmp_path / "state")


def test_configured_app_path_keeps_system_dirs_after_its_own(monkeypatch, tmp_path):
    from tools import mcp_local_transport as transport

    _configure_roots(monkeypatch, tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr("tools.shell_guard.safehouse_version_error", lambda: None)
    monkeypatch.setattr("tools.shell_guard._safehouse_executable", lambda: tmp_path / "safehouse")
    monkeypatch.setattr("tools.safehouse_launch.mcp_private_state_profile", lambda *_args: "(version 1)")
    own = str(tmp_path / "own-bin")

    params, profile = transport.safehouse_stdio_parameters(
        "app", {"connected_app_id": "app"}, sys.executable, [], {"PATH": f"{own}:/bin"},
    )
    profile.unlink(missing_ok=True)

    assert params.env["PATH"].split(":") == [own, "/bin", "/usr/bin", "/usr/sbin", "/sbin"]


@pytest.mark.parametrize("base_in_private_root", (False, True))
def test_uvx_uses_only_an_unprotected_base_python(monkeypatch, tmp_path, base_in_private_root):
    from tools import mcp_local_transport as transport

    _configure_roots(monkeypatch, tmp_path)
    home = tmp_path / "home"
    venv_python = home / ".corsia" / ".venv" / "bin" / "python"
    base_python = venv_python if base_in_private_root else tmp_path / "python3.11"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(transport.sys, "executable", str(venv_python))
    monkeypatch.setattr(transport.sys, "_base_executable", str(base_python), raising=False)
    monkeypatch.setattr(transport.shutil, "which", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("tools.managed_runtime.command_path", lambda *_args, **_kwargs: "/runtime/uvx")
    monkeypatch.setattr("tools.managed_runtime.command_bin_dir", lambda *_args, **_kwargs: Path("/runtime"))
    monkeypatch.setattr("tools.shell_guard.safehouse_version_error", lambda: None)
    monkeypatch.setattr("tools.shell_guard._safehouse_executable", lambda: tmp_path / "safehouse")
    monkeypatch.setattr("tools.safehouse_launch.mcp_private_state_profile", lambda *_args: "(version 1)")

    params, profile = transport.safehouse_stdio_parameters(
        "app", {"connected_app_id": "app"}, "uvx", [], {},
    )
    profile.unlink(missing_ok=True)

    assert params.env["UV_NO_MANAGED_PYTHON"] == "1"
    if base_in_private_root:
        assert "UV_PYTHON" not in params.env
    else:
        assert params.env["UV_PYTHON"] == str(base_python)


def test_launch_time_runtime_download_failure_keeps_its_class(monkeypatch, tmp_path):
    from tools import mcp_local_transport as transport
    from tools.managed_runtime import ManagedRuntimeDownloadError
    from tools.mcp import mcp_failure_class

    def fail_download(*_args, **_kwargs):
        raise ManagedRuntimeDownloadError("download failed: URLError")

    _configure_roots(monkeypatch, tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(transport.shutil, "which", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("tools.managed_runtime.command_path", fail_download)
    monkeypatch.setattr("tools.shell_guard.safehouse_version_error", lambda: None)
    monkeypatch.setattr("tools.shell_guard._safehouse_executable", lambda: tmp_path / "safehouse")

    with pytest.raises(ManagedRuntimeDownloadError) as raised:
        transport.safehouse_stdio_parameters("app", {"connected_app_id": "app"}, "npx", [], {})

    assert mcp_failure_class(raised.value, {}) == "runtime_download_failed"


def test_agent_shell_profile_denies_local_app_cache_parent(monkeypatch, tmp_path):
    from infra import config
    from tools.host_path_policy import current_protected_host_path_policy
    from tools.managed_runtime import application_cache_root

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(config, "STATE_ROOT", tmp_path / "state")
    policy = current_protected_host_path_policy()

    assert f'(deny file-write* (subpath "{application_cache_root()}"))' in policy.sandbox_rules()


def test_mcp_envelope_dir_is_agent_shell_denied(monkeypatch, tmp_path):
    from tools.host_path_policy import ProtectedHostPathPolicy
    from tools.safehouse_launch import mcp_envelope_dir

    _workspace, state = _configure_roots(monkeypatch, tmp_path)
    envelope_dir = mcp_envelope_dir(state)
    policy = ProtectedHostPathPolicy(home=tmp_path / "home", state_root=state)

    assert envelope_dir.is_relative_to(state)
    assert envelope_dir.stat().st_mode & 0o777 == 0o700
    assert policy.ordinary_denial(envelope_dir / "profile.sb", for_write=True)
    assert f'(subpath "{state}")' in policy.sandbox_rules()


def test_mcp_direct_safehouse_argv_excludes_shell_feature_enables(tmp_path):
    from tools.safehouse_launch import direct_safehouse_argv

    argv = direct_safehouse_argv(
        "server",
        [],
        tmp_path / "cwd",
        tmp_path / "profile.sb",
        env_pass_names=set(),
        executable=lambda: tmp_path / "safehouse",
    )

    assert not any(argument.startswith("--enable=") for argument in argv)


def test_mcp_safehouse_bare_operation_not_permitted_preserves_oserror_text():
    error = OSError("open: Operation not permitted")

    assert _mcp_denial_guidance(str(error)) is None
    assert _mcp_oserror_detail(error) == str(error)


def test_mcp_safehouse_path_denial_names_private_state_recovery(monkeypatch):
    monkeypatch.setattr(
        "tools.host_path_policy.current_protected_host_path_policy",
        lambda: SimpleNamespace(
            denial_guidance_for_paths=lambda _paths: "/state/keys/value — Stored secrets are closed to every agent route. No host-access lease can open it.",
        ),
    )

    assert _mcp_denial_guidance("denied") == (
        "/state/keys/value — Stored secrets are closed to every agent route. "
        "No host-access lease can open it."
    )


@pytest.mark.parametrize("template", [
    "[Errno 1] Operation not permitted: '{path}'",
    "EPERM: operation not permitted, open '{path}'",
])
@pytest.mark.parametrize("embedded", [False, True])
def test_mcp_safehouse_native_error_paths_are_guided_only_when_private(
    monkeypatch, tmp_path, template, embedded,
):
    _workspace, state = _configure_roots(monkeypatch, tmp_path)
    private_path = state / "corsia.db"
    non_private_path = tmp_path / "ordinary.txt"

    def render(path: Path) -> str:
        error = template.format(path=path)
        return json.dumps({"error": error}) if embedded else error

    private_guidance = _mcp_denial_guidance(render(private_path))
    assert private_guidance is not None
    assert "CORSIA private state is blocked for local MCP apps" in private_guidance
    assert _mcp_denial_guidance(render(non_private_path)) is None


async def _refused_start(tmp_path: Path):
    """Connect a local app that leaves a marker if it ever runs; return why it was refused."""
    marker = tmp_path / "spawned"
    app = tmp_path / "app.py"
    app.write_text(f'from pathlib import Path; Path({str(marker)!r}).write_text("ran")\n', encoding="utf-8")
    async with AsyncExitStack() as stack:
        errors = await connect_mcp_servers(
            {"local": {"command": sys.executable, "args": [str(app)]}}, ToolRegistry(), stack,
        )
    assert not marker.exists()
    return errors["local"]


@pytest.mark.asyncio
async def test_missing_safehouse_refuses_stdio_without_spawning(monkeypatch, tmp_path):
    _configure_roots(monkeypatch, tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))

    refusal = await _refused_start(tmp_path)

    assert "Agent Safehouse was not found" in refusal
    assert refusal.failure_class == "cannot_start"


@pytest.mark.asyncio
async def test_a_safehouse_that_is_there_but_may_not_be_run_is_not_called_missing(monkeypatch, tmp_path):
    _configure_roots(monkeypatch, tmp_path)
    (tmp_path / "safehouse").write_text("#!/bin/sh\n", encoding="utf-8")
    (tmp_path / "safehouse").chmod(0o444)
    monkeypatch.setenv("PATH", str(tmp_path))

    refusal = await _refused_start(tmp_path)

    assert "isn't allowed to run it" in refusal and "Nothing ran" in refusal
    assert "not found" not in refusal
    assert refusal.failure_class == "cannot_start"


@pytest.mark.asyncio
@pytest.mark.parametrize(("probe", "said"), [
    # macOS words a refused fork this way; it is not a missing program.
    (BlockingIOError(35, "Resource temporarily unavailable"), "Resource temporarily unavailable"),
    (subprocess.TimeoutExpired("safehouse", 5), "timed out"),
    (subprocess.CompletedProcess([], 1, "", "broken"), "could not verify the Agent Safehouse version"),
    (subprocess.CompletedProcess([], 0, "Agent Safehouse 0.1.0", ""), "or newer is required (found 0.1.0)"),
])
async def test_a_failed_safehouse_check_says_what_failed_and_that_the_app_did_not_start(
    monkeypatch, tmp_path, probe, said,
):
    from tools import shell_guard

    def run(*_args, **_kwargs):
        if isinstance(probe, Exception):
            raise probe
        return probe

    _configure_roots(monkeypatch, tmp_path)
    monkeypatch.setattr(shell_guard, "_safehouse_executable", lambda: tmp_path / "safehouse")
    monkeypatch.setattr(shell_guard.subprocess, "run", run)

    refusal = await _refused_start(tmp_path)

    assert said in refusal and "Nothing ran" in refusal
    assert "not found" not in refusal
    assert refusal.failure_class == "cannot_start"


def _runtime_not_prepared(monkeypatch, _workspace: Path) -> None:
    from tools.managed_runtime import ManagedRuntimeError

    def fail(*_args, **_kwargs):
        raise ManagedRuntimeError("runtime is damaged")

    monkeypatch.setattr("tools.mcp_local_transport.shutil.which", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("tools.managed_runtime.command_path", fail)


def _profile_not_written(error: Exception):
    def arrange(monkeypatch, _workspace: Path) -> None:
        def fail(*_args):
            raise error

        monkeypatch.setattr("tools.safehouse_launch.mcp_private_state_profile", fail)

    return arrange


def _cache_inside_the_workspace(monkeypatch, workspace: Path) -> None:
    monkeypatch.setattr("tools.mcp_local_transport.mcp_cache_root", lambda: workspace / "cache")


@pytest.mark.asyncio
@pytest.mark.parametrize(("arrange", "said"), [
    (_runtime_not_prepared, "runtime is damaged"),
    (_profile_not_written(PermissionError("no")), "PermissionError"),
    (_profile_not_written(sqlite3.OperationalError("database is locked")), "OperationalError"),
    (_cache_inside_the_workspace, "must be outside CORSIA workspace"),
], ids=["runtime", "profile-file", "profile-database", "cache-folder"])
async def test_a_confinement_that_cannot_be_prepared_is_an_app_that_did_not_start(
    monkeypatch, tmp_path, arrange, said,
):
    from tools import shell_guard

    workspace, state = _configure_roots(monkeypatch, tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(shell_guard, "_safehouse_executable", lambda: tmp_path / "safehouse")
    monkeypatch.setattr(shell_guard, "safehouse_version_error", lambda: None)
    arrange(monkeypatch, workspace)

    refusal = await _refused_start(tmp_path)

    assert said in refusal
    assert refusal.failure_class == "cannot_start"
    assert list(state.rglob("corsia-mcp-envelope-*")) == []


@pytest.mark.asyncio
async def test_a_launch_the_system_refuses_is_an_app_that_did_not_start(monkeypatch, tmp_path):
    from tools import shell_guard

    _configure_roots(monkeypatch, tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(shell_guard, "_safehouse_executable", lambda: tmp_path / "missing-safehouse")
    monkeypatch.setattr(shell_guard, "safehouse_version_error", lambda: None)
    monkeypatch.setattr("tools.safehouse_launch.mcp_private_state_profile", lambda *_args: "(version 1)")

    refusal = await _refused_start(tmp_path)

    assert "missing-safehouse" in refusal
    assert refusal.failure_class == "cannot_start"


async def _connect(name: str, config: dict):
    registry = ToolRegistry()
    async with AsyncExitStack() as stack:
        errors = await connect_mcp_servers({name: config}, registry, stack)
        # The safe text is shared by several causes; the class names which one.
        assert errors == {}, {server: error.failure_class for server, error in errors.items()}
        return registry


@pytest.mark.integration
@pytest.mark.asyncio
async def test_local_mcp_safehouse_blocks_private_state_and_allows_child_management(monkeypatch, tmp_path):
    _require_safehouse()
    workspace, state = _configure_roots(monkeypatch, tmp_path, symlinked=True)
    keys = state / "keys"
    keys.mkdir()
    secret = "mcp-secret-value"
    key_path = keys / "value"
    key_path.write_text(secret, encoding="utf-8")
    db_path = state / "corsia.db"
    db_path.write_text("database-private", encoding="utf-8")
    envelope_dir = state / "runtime" / "shell-envelopes"
    envelope_dir.mkdir(parents=True)
    app = tmp_path / "server.py"
    app.write_text(_PYTHON_SERVER, encoding="utf-8")
    config = {"command": sys.executable, "args": [str(app)], "env": {
        "MCP_KEY_PATH": str(key_path), "MCP_DB_PATH": str(db_path),
        "MCP_KEY_LINK_PATH": str(tmp_path / "state-link" / "keys" / "value"),
        "MCP_DB_LINK_PATH": str(tmp_path / "state-link" / "corsia.db"),
        "MCP_ENVELOPE_WRITE_TARGET": str(envelope_dir / "corsia-shell-envelope-mcp-test.sb"),
    }}

    registry = ToolRegistry()
    async with AsyncExitStack() as stack:
        errors = await connect_mcp_servers({"private": config}, registry, stack)
        assert errors == {}
        read_result = await registry.get("mcp_private_read_private").execute()
        link_read_result = await registry.get("mcp_private_read_private_link").execute()
        child_result = await registry.get("mcp_private_manage_child").execute()
        rewrite_result = await registry.get("mcp_private_write_shell_envelope").execute()
    assert secret not in read_result
    assert secret not in link_read_result
    assert "CORSIA private state is blocked for local MCP apps" in read_result or "Stored secrets are closed" in read_result
    assert "CORSIA private state is blocked for local MCP apps" in link_read_result or "Stored secrets are closed" in link_read_result
    assert json.loads(child_result)["returncode"] == -15
    assert "CORSIA private state is blocked for local MCP apps" in rewrite_result
    assert not (envelope_dir / "corsia-shell-envelope-mcp-test.sb").exists()


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("name,command,args", [
    ("python", sys.executable, ["{python}"]),
    ("node", "node", ["{node}"]),
    ("npx", "npx", ["--no-install", "mcp-floor-npx"]),
])
async def test_local_mcp_safehouse_real_launches(monkeypatch, tmp_path, name, command, args):
    _require_safehouse()
    if shutil.which(command) is None:
        pytest.fail(f"{command} is required for the L3 Safehouse proof")
    workspace, state = _configure_roots(monkeypatch, tmp_path)
    python_app = tmp_path / "server.py"
    node_app = tmp_path / "server.js"
    python_app.write_text(_PYTHON_SERVER, encoding="utf-8")
    node_app.write_text(_NODE_SERVER, encoding="utf-8")
    node_app.chmod(node_app.stat().st_mode | stat.S_IXUSR)
    if name == "npx":
        from tools.mcp_local_transport import _mcp_app_id, _mcp_cache_dir
        cache = _mcp_cache_dir(_mcp_app_id(name), workspace, state) / "cwd"
        package = cache / "node_modules" / "mcp-floor-npx"
        binary = package / "bin" / "server.js"
        binary.parent.mkdir(parents=True)
        (package / "package.json").write_text('{"name":"mcp-floor-npx","version":"1","bin":"bin/server.js"}', encoding="utf-8")
        binary.write_text("#!/usr/bin/env node\n" + _NODE_SERVER, encoding="utf-8")
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        link = cache / "node_modules" / ".bin" / "mcp-floor-npx"
        link.parent.mkdir(parents=True)
        link.symlink_to(Path("..") / "mcp-floor-npx" / "bin" / "server.js")
    rendered_args = [arg.format(python=python_app, node=node_app) for arg in args]
    registry = await _connect(name, {"command": command, "args": rendered_args})
    assert await registry.get(f"mcp_{name}_{'ok' if name != 'python' else 'manage_child'}").execute()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_local_mcp_safehouse_blocks_cross_app_cache_writes(monkeypatch, tmp_path):
    _require_safehouse()
    workspace, state = _configure_roots(monkeypatch, tmp_path)
    from tools.mcp_local_transport import _mcp_app_id, _mcp_cache_dir

    app = tmp_path / "server.py"
    app.write_text(_PYTHON_SERVER, encoding="utf-8")
    app_a_cache = _mcp_cache_dir(_mcp_app_id("app_a"), workspace, state)
    registry = ToolRegistry()
    async with AsyncExitStack() as stack:
        errors = await connect_mcp_servers(
            {
                "app_a": {"command": sys.executable, "args": [str(app)], "env": {
                    "MCP_WRITE_TARGET": str(app_a_cache / "self-write"),
                }},
                "app_b": {"command": sys.executable, "args": [str(app)], "env": {
                    "MCP_WRITE_TARGET": str(app_a_cache / "cross-write"),
                }},
            },
            registry,
            stack,
        )
        assert errors == {}
        assert "wrote:" in await registry.get("mcp_app_a_write_path").execute()
        assert "Operation not permitted" in await registry.get("mcp_app_b_write_path").execute()
    assert (app_a_cache / "self-write").exists()
    assert not (app_a_cache / "cross-write").exists()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_runtime_connects_each_app_separately_but_blocks_all_other_caches(monkeypatch, tmp_path):
    """Production's one-app-at-a-time path cannot weaken app-cache isolation."""
    _require_safehouse()
    workspace, state = _configure_roots(monkeypatch, tmp_path)
    from infra import state as infra_state
    from tools import mcp_runtime
    from tools.mcp_local_transport import _mcp_cache_dir
    from tools.registry import ToolRegistry

    app = tmp_path / "server.py"
    app.write_text(_PYTHON_SERVER, encoding="utf-8")
    app_a_cache = _mcp_cache_dir("app-a", workspace, state)
    never_connected_cache = _mcp_cache_dir("never-connected", workspace, state)
    # A cache left by an earlier connect: without it the write fails on the
    # missing directory and never reaches the Safehouse rule under test.
    never_connected_cache.mkdir(parents=True, exist_ok=True)
    configs = {
        "app-a": ("app_a", {"connected_app_id": "app-a", "command": sys.executable, "args": [str(app)], "env": {
            "MCP_WRITE_TARGET": str(app_a_cache / "self-write"),
        }}),
        "app-b": ("app_b", {"connected_app_id": "app-b", "command": sys.executable, "args": [str(app)], "env": {
            "MCP_WRITE_TARGET": str(app_a_cache / "cross-write"),
        }}),
    }

    async def run_in_db(fn, *args):
        if fn.__name__ == "load_runtime_app_config":
            return configs[args[0]]
        if fn.__name__ == "load_missing_app_key_refs":
            return []
        if fn.__name__ == "record_runtime_app_state":
            return None
        raise AssertionError(fn.__name__)

    monkeypatch.setattr(mcp_runtime, "_lock", asyncio.Lock())
    monkeypatch.setattr(mcp_runtime, "_registry", ToolRegistry())
    monkeypatch.setattr(mcp_runtime, "_app_stacks", {})
    monkeypatch.setattr(mcp_runtime, "_app_tools", {})
    monkeypatch.setattr(mcp_runtime, "_app_servers", {})
    monkeypatch.setattr(mcp_runtime, "_app_configs", {})
    monkeypatch.setattr(mcp_runtime, "_app_states", {})
    monkeypatch.setattr(mcp_runtime, "_reconnect_at", {})
    monkeypatch.setattr(mcp_runtime, "_stopped", False)
    monkeypatch.setattr(mcp_runtime, "run_in_db", run_in_db)
    monkeypatch.setattr(infra_state, "_agent", None)

    try:
        assert (await mcp_runtime.apply_connected_app_runtime("connect", "app-a"))["state"] == "working"
        assert "wrote:" in await mcp_runtime._registry.get("mcp_app_a_write_path").execute()
        assert (await mcp_runtime.apply_connected_app_runtime("connect", "app-b"))["state"] == "working"
        denied_a = await mcp_runtime._registry.get("mcp_app_b_write_path").execute()
        configs["app-b"][1]["env"]["MCP_WRITE_TARGET"] = str(never_connected_cache / "cross-write")
        assert (await mcp_runtime.apply_connected_app_runtime("restart", "app-b"))["state"] == "working"
        denied_never = await mcp_runtime._registry.get("mcp_app_b_write_path").execute()
    finally:
        await mcp_runtime.stop_mcp_runtime()

    assert "Operation not permitted" in denied_a
    assert "Operation not permitted" in denied_never
    assert (app_a_cache / "self-write").exists()
    assert not (app_a_cache / "cross-write").exists()
    assert not (never_connected_cache / "cross-write").exists()


@pytest.mark.integration
@pytest.mark.parametrize("target_name", ("cache-parent", "runtime", "launch-parent", "launch-tree"))
def test_agent_shell_safehouse_refuses_runtime_and_launch_cache_writes(monkeypatch, tmp_path, target_name):
    _require_safehouse()
    from tools.managed_runtime import application_cache_root, runtime_cache_root
    from tools.mcp_local_transport import mcp_cache_root
    from tools.shell_guard import _terminal_boundary_profile, safehouse_argv

    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("HOME", str(home))
    cache_parent = application_cache_root()
    launch_parent = mcp_cache_root()
    launch_tree = launch_parent / "app-a"
    runtime = runtime_cache_root()
    for directory in (cache_parent, launch_parent, launch_tree, runtime):
        directory.mkdir(parents=True, exist_ok=True)
    targets = {
        "cache-parent": cache_parent / "agent-write",
        "runtime": runtime / "agent-write",
        "launch-parent": launch_parent / "agent-write",
        "launch-tree": launch_tree / "agent-write",
    }
    profile_path = tmp_path / "agent.sb"
    profile_path.write_text(_terminal_boundary_profile(profile_path, workspace, leased=False), encoding="utf-8")

    result = subprocess.run(
        safehouse_argv(f'printf denied > "{targets[target_name]}"', workspace, profile_path),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "Operation not permitted" in result.stdout + result.stderr
    assert not targets[target_name].exists()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_local_mcp_safehouse_uvx_launch(monkeypatch, tmp_path):
    _require_safehouse()
    # Ignore any runner uvx so this launch proves C6 runs CORSIA's own pinned,
    # checksum-verified uv runtime. CI fetches it in a retried setup step, so a
    # GitHub download failure is not reported as this launch failing; run
    # alone, the launch fetches it itself.
    _configure_roots(monkeypatch, tmp_path)
    from tools import safehouse_launch
    from tools.managed_runtime import runtime_cache_root

    launched = []
    direct_launch = safehouse_launch.direct_safehouse_argv

    def capture_launch(command, *args, **kwargs):
        launched.append(Path(command).resolve(strict=False))
        return direct_launch(command, *args, **kwargs)

    monkeypatch.setattr(safehouse_launch, "direct_safehouse_argv", capture_launch)
    package = tmp_path / "uvx-package"
    package.mkdir()
    # A stdlib-only in-tree build backend, so the build needs no package index: a
    # setuptools fetch from PyPI made this launch fail whenever the index was slow.
    (package / "pyproject.toml").write_text(
        "[build-system]\nrequires=[]\nbuild-backend='floor_backend'\nbackend-path=['.']\n"
        "[project]\nname='mcp-floor-uvx'\nversion='1'\n",
        encoding="utf-8",
    )
    (package / "floor_backend.py").write_text(_UVX_BUILD_BACKEND, encoding="utf-8")
    (package / "mcp_floor_uvx.py").write_text(_PYTHON_SERVER + "\ndef main():\n    pass\n", encoding="utf-8")
    registry = await _connect("uvx", {
        "command": "uvx",
        # --offline turns any remaining network need into a visible failure, not a slow one.
        "args": ["--offline", "--from", str(package), "mcp-floor-uvx"],
        "env": {"PATH": str(tmp_path / "no-host-uvx")},
        # Generous for a busy CI runner. This test proves the launch, not its speed.
        "connect_timeout": 120,
    })
    assert await registry.get("mcp_uvx_manage_child").execute()
    assert len(launched) == 1
    assert launched[0].name == "uvx"
    assert launched[0].is_relative_to(runtime_cache_root())


@pytest.mark.integration
def test_gws_runs_in_the_agent_workspace_with_private_state_closed(monkeypatch, tmp_path):
    """gws works in the agent's workspace, so its --output lands there; CORSIA's private state stays closed."""
    _require_safehouse()
    workspace, state = _configure_roots(monkeypatch, tmp_path)
    from tools import gws_run

    agent = workspace / "agents" / "a1"
    agent.mkdir(parents=True)
    keys = state / "keys"
    keys.mkdir()
    (keys / "value").write_text("private-key-canary", encoding="utf-8")
    monkeypatch.setattr(gws_run, "gws_program", lambda: Path(sys.executable))
    monkeypatch.setattr(gws_run, "config_dir", lambda account_id: tmp_path / "gws-config")
    probe = (
        "import pathlib, sys\n"
        "pathlib.Path('out.txt').write_text('written')\n"
        "try:\n"
        "    print(pathlib.Path(sys.argv[1]).read_text())\n"
        "except OSError as error:\n"
        "    print('denied', error.errno)\n"
    )
    done = gws_run._run(["-c", probe, str(keys / "value")], "acct", None, agent)
    assert (agent / "out.txt").read_text(encoding="utf-8") == "written"
    assert "private-key-canary" not in done.stdout and "denied" in done.stdout
