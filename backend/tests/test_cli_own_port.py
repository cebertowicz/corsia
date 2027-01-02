"""`corsia` API commands call the install they belong to, on whatever port it uses.

Each run uses this checkout's own script with a disposable home, workspace and
env file. Nothing here reaches a real backend.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from infra.default_port import DEFAULT_BACKEND_PORT


REPO = Path(__file__).resolve().parents[2]
CHOSEN = "http://other.test:9"
COMMANDS = [
    ["delegate", "status", "thread-x"],
    ["doc", "comments", "doc-x"],
    ["context", "attach"],
    ["providers", "list"],
    ["perf", "routes"],
]


@pytest.fixture
def corsia(tmp_path):
    (tmp_path / "home").mkdir()
    env_file = tmp_path / "env"
    recorder = tmp_path / "python"
    recorder.write_text('#!/bin/sh\nprintf "%s\\n" "$CORSIA_API_BASE"\n')
    recorder.chmod(0o755)

    def run(args, *, python=recorder, env_lines="", **extra):
        env_file.write_text(env_lines)
        return subprocess.run(
            ["bash", str(REPO / "scripts" / "corsia"), *args],
            env={
                "HOME": str(tmp_path / "home"),
                "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin"),
                "CORSIA_ENV_FILE": str(env_file),
                "CORSIA_PYTHON": str(python),
                "CORSIA_WORKSPACE": str(tmp_path / "workspace"),
                "CORSIA_STATE_DIR": str(tmp_path / "state"),
                "CORSIA_API_TOKEN": "test-token",
                "CORSIA_TEST_MODE": "1",
                "CORSIA_ANALYTICS_DISABLE": "1",
                **extra,
            },
            capture_output=True, text=True, timeout=60,
        )

    return run


def _base(result) -> str:
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout.strip()


@pytest.mark.parametrize("args", COMMANDS, ids=lambda args: args[0])
def test_command_calls_the_configured_port(corsia, args):
    assert _base(corsia(args, BACKEND_PORT="47895")) == "http://127.0.0.1:47895"
    assert _base(corsia(args, env_lines="BACKEND_PORT=47896\n")) == "http://127.0.0.1:47896"


@pytest.mark.parametrize("args", COMMANDS, ids=lambda args: args[0])
def test_command_without_a_port_calls_the_default(corsia, args):
    assert _base(corsia(args)) == f"http://127.0.0.1:{DEFAULT_BACKEND_PORT}"


@pytest.mark.parametrize("args", COMMANDS, ids=lambda args: args[0])
def test_an_address_the_person_set_wins_over_the_port(corsia, args):
    assert _base(corsia(args, BACKEND_PORT="47895", CORSIA_API_BASE=CHOSEN)) == CHOSEN
    # A plain line in the env file is not exported by itself.
    lines = f"CORSIA_API_BASE={CHOSEN}\nBACKEND_PORT=47895\n"
    assert _base(corsia(args, env_lines=lines)) == CHOSEN


def test_a_request_arrives_at_the_configured_port_and_base_still_wins(corsia):
    class Backend(BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.seen.append(self.path.split("?")[0])
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *_args):
            pass

    own, other = servers = [HTTPServer(("127.0.0.1", 0), Backend) for _ in range(2)]
    for server in servers:
        server.seen = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = str(own.server_port)
        args = ["doc", "comments", "doc-x"]
        # First, so that a regression fails here and never calls a real backend.
        assert _base(corsia(args, BACKEND_PORT=port)) == f"http://127.0.0.1:{port}"
        corsia(args, python=sys.executable, BACKEND_PORT=port)
        assert own.seen and not other.seen

        own.seen.clear()
        corsia(["doc", "--base", f"http://127.0.0.1:{other.server_port}", "comments", "doc-x"],
               python=sys.executable, BACKEND_PORT=port)
        assert other.seen and not own.seen
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


def test_a_source_install_still_has_no_mcp_command(corsia):
    result = corsia(["mcp", "list"], BACKEND_PORT="47895")
    assert "Usage: corsia <command> [--force]" in result.stdout
    assert "127.0.0.1" not in result.stdout
