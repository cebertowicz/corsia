"""A shell held in a loop ends with the test process that held it, and runs nothing more."""
from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest

#: Stands in for the test process: starts a held shell in its own session, as the service tests do.
_TEST_PROCESS = """
import subprocess, sys, time
from held_shell import END_WITH_TEST
script = sys.argv[2].replace("END_WITH_TEST", END_WITH_TEST)
subprocess.Popen([sys.argv[1], "-c", script], start_new_session=True)
time.sleep(60)
"""
_LOOP = "echo $$; while :; do END_WITH_TEST; sleep 0.05; done"


@pytest.mark.parametrize("shell", ["/bin/bash", "/bin/sh"])
@pytest.mark.parametrize("held", [_LOOP, f"( {_LOOP} )"], ids=["main-shell", "subshell"])
def test_a_held_shell_ends_with_its_test_and_runs_nothing_after(shell: str, held: str) -> None:
    script = f"trap 'echo clean-up' EXIT; {held}; echo after"
    holder = subprocess.Popen(
        [sys.executable, "-c", _TEST_PROCESS, shell, script],
        cwd=Path(__file__).parent,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None
    pid = int(holder.stdout.readline())
    holder.kill()
    holder.wait()  # a dead process still answers kill -0 until it is collected
    try:
        # The held shell has the other end of this pipe, so the read ends only when it is gone.
        assert holder.communicate(timeout=20)[0] == ""
    except subprocess.TimeoutExpired:
        os.killpg(pid, signal.SIGKILL)
        raise
