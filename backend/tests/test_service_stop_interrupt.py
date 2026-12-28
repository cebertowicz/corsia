"""Ctrl-C while a stop waits for the old server to exit."""

from __future__ import annotations

from pathlib import Path
import signal
import subprocess

_HANG_GUARD_SECONDS = 30


def test_one_ctrl_c_ends_a_stop_that_waits_for_the_server(tmp_path: Path) -> None:
    """Bash drops a Ctrl-C when the helper it is waiting for exits instead of dying of it.

    The one signal goes to the first helper the wait runs. A `seq` exits normally,
    as the real one does when it is already on its way out; a `sleep` dies of it.
    """
    script = tmp_path / "command.sh"
    script.write_text("""
source scripts/corsia.d/runtime.sh
server=$1 sent=$2 main=$$ BACKEND_PORT=0
backend_pids() { echo "$server"; }
backend_pid_serves_this_checkout() { :; }
ok() { echo "ok: $1"; }
warn() { echo "went on: $1"; }
fail() { echo "went on: $1"; }
seq() { echo 1; echo 2; exec 1>&-; touch "$sent"; /bin/sleep 0.3; kill -INT "$main"; exit 0; }
sleep() {
    [ ! -e "$sent" ] || return 0
    touch "$sent"
    ( /bin/sleep 0.3; kill -INT 0 ) &
    /bin/sleep 20
}
run_owned_restart_lifecycle stop_backend
""")
    # A server that does not exit on TERM, so the stop has to wait for it.
    server = subprocess.Popen(
        ["/bin/sh", "-c", "trap '' TERM; echo ready; exec sleep 60"],
        stdout=subprocess.PIPE, start_new_session=True,
    )
    try:
        assert server.stdout is not None and server.stdout.readline() == b"ready\n"
        ended = subprocess.run(
            ["/bin/bash", str(script), str(server.pid), str(tmp_path / "sent")],
            cwd=Path(__file__).parents[2], capture_output=True, text=True,
            timeout=_HANG_GUARD_SECONDS, start_new_session=True,
        )
        still_running = server.poll() is None
    finally:
        server.kill()
        server.communicate()

    assert (tmp_path / "sent").exists(), ended
    assert ended.returncode in {-signal.SIGINT, 128 + signal.SIGINT}, ended
    assert ended.stdout == "", ended
    assert still_running, "the interrupted stop force-killed the server"
