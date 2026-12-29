"""Ctrl-C while a stop waits for the old server to exit."""

from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import threading

import pytest

_BASH = "/bin/bash"
_HANG_GUARD_SECONDS = 30

_STOP = """
source scripts/corsia.d/runtime.sh
server=$1 BACKEND_PORT=0
backend_pids() { echo "$server"; }
backend_pid_serves_this_checkout() { :; }
ok() { echo stopped; }
warn() { echo force-killed; }
fail() { echo "failed: $1"; }
_corsia_manual_restart_cleanup() { echo clean-up; }
# The test collects the killed server on a thread of its own; the stop looks for it only once that is done.
kill() {
  [ "$1" = -9 ] || { builtin kill "$@"; return; }
  echo "force-kill after waits of $(xargs < "$SENT"), handler: $(trap -p INT)"
  builtin kill "$@"
  while builtin kill -0 "$2" 2>/dev/null; do /bin/sleep 0.01; done
}
"""

# Stands in for `sleep` and `seq`. The first one run gets a Ctrl-C with the rest of the
# process group and finishes normally all the same, as a program does that is already on
# its way out. It sends the Ctrl-C once the shell that started it sleeps, which it does only
# to wait for it. If it can't see that shell, it sends nothing and the test fails. Any later one
# notes its arguments and returns at once, so a stop that goes on is quick to say so.
_HELPER = """#!/bin/sh
trap 'exit 0' INT
case "$0" in */seq) echo 1; echo 2;; esac
[ -e "$SENT" ] && { echo "$*" >> "$SENT"; exit 0; }
exec 1>&-
touch "$SENT"
while :; do case "$(ps -o stat= -p "$PPID")" in S*) break;; "") exit 1;; esac; done
kill -INT 0
/bin/sleep 5
"""


@pytest.fixture
def run_stop(tmp_path: Path):
    """Run a script that has a real server to stop; say how it ended and if the server is still up."""

    def run(script: str, *, server_ignores_term: bool, ctrl_c: bool = False):
        helpers = tmp_path / "helpers"
        helpers.mkdir()
        for name in ("sleep", "seq"):
            (helpers / name).write_text(_HELPER)
            (helpers / name).chmod(0o755)
        sent = tmp_path / "sent"
        if not ctrl_c:
            sent.touch()
        path = f"{helpers}:/usr/bin:/bin" if ctrl_c or server_ignores_term else "/usr/bin:/bin"
        command = tmp_path / "command.sh"
        command.write_text(_STOP + script)
        ignore = "trap '' TERM; " if server_ignores_term else ""
        server = subprocess.Popen(
            ["/bin/sh", "-c", f"{ignore}echo ready; exec /bin/sleep 60"],
            stdout=subprocess.PIPE, start_new_session=True,
        )
        try:
            assert server.stdout is not None and server.stdout.readline() == b"ready\n"
            # Collect the server when it ends, or the stop would still find its process.
            threading.Thread(target=server.wait).start()
            ended = subprocess.run(
                [_BASH, str(command), str(server.pid)],
                cwd=Path(__file__).parents[2], capture_output=True, text=True,
                env={"PATH": path, "SENT": str(sent)},
                timeout=_HANG_GUARD_SECONDS, start_new_session=True,
            )
            return ended, server.returncode is None, sent.exists()
        finally:
            server.kill()
            server.wait()

    return run


def _ps_works() -> bool:
    try:
        return subprocess.run(
            ["ps", "-p", str(os.getpid())], capture_output=True, env={"PATH": "/usr/bin:/bin"},
        ).returncode == 0
    except OSError:
        return False


@pytest.mark.skipif(not _ps_works(), reason="ps can't run here, so nothing shows that Bash is waiting")
def test_one_ctrl_c_ends_a_stop_that_waits_for_the_server(run_stop) -> None:
    ended, server_is_up, sent = run_stop(
        "run_owned_restart_lifecycle stop_backend; echo went on", server_ignores_term=True, ctrl_c=True)

    assert sent
    assert ended.returncode in {-signal.SIGINT, 128 + signal.SIGINT}, ended
    assert ended.stdout == "clean-up\n", ended
    assert server_is_up, "the interrupted stop force-killed the server"


@pytest.mark.parametrize(("server_ignores_term", "said"), [
    (False, "stopped\n"),
    (True, f"force-kill after waits of {' '.join(['1'] * 15)}, handler: \nforce-killed\n"),
])
def test_what_follows_the_wait_has_no_ctrl_c_handler(run_stop, server_ignores_term: bool, said: str) -> None:
    ended, _, _ = run_stop('stop_backend; echo "handler after: $(trap -p INT)"', server_ignores_term=server_ignores_term)

    assert ended.stdout == said + "handler after: \n", ended


def test_the_detached_restart_shell_keeps_its_own_ctrl_c_handler(run_stop) -> None:
    ended, _, _ = run_stop(
        "trap 'exit 130' INT; _CORSIA_LIFECYCLE_ENVELOPE_ACTIVE=true; stop_backend; trap -p INT",
        server_ignores_term=False)

    assert ended.stdout == "stopped\ntrap -- 'exit 130' SIGINT\n", ended
