"""A Claude fork refused before its input leaves its exit code and stderr in the log (corsia#3519).

These use a real child process: what matters is what the pipes hold as it exits.
"""

from __future__ import annotations

import asyncio
import os
import re
import signal
import sys
import time
from dataclasses import replace

import pytest
from loguru import logger

from core import fork_cc_cold as cold
from core import fork_cc_io
from core.checkpoint_fork_kind import CHECKPOINT_KIND
from core.fork_account import admit_fork
from core.fork_types import ProviderForkRejected
from tests.test_checkpoint_cold_budget import (
    _admission,
    seeded_cc_thread as seeded_cc_thread,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.usefixtures("signed_in_defaults", "seeded_cc_thread"),
]

_DIES = "import sys; sys.stderr.write('No conversation {found}\\n'); sys.exit(3)"
_SILENT = "import sys, time; sys.stderr.write('still starting\\n'); sys.stderr.flush(); time.sleep(60)"
# More than a pipe holds, written before the first answer.
_NOISY = "import sys; sys.stderr.write('x' * 1_000_000 + 'last words'); sys.stderr.flush(); sys.exit(4)"

# Its child outlives it and keeps only stderr open.
_LEAVES_A_CHILD = (
    "import subprocess, sys;"
    " child = subprocess.Popen(['sleep', '60'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL);"
    " sys.stderr.write(f'left child {child.pid}.'); sys.exit(5)"
)


@pytest.fixture
def warnings():
    lines: list[str] = []
    sink = logger.add(lines.append, level="WARNING", format="{message}")
    yield lines
    logger.remove(sink)


async def _run(monkeypatch, script: str, *, warm: bool = False):
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    request = _admission(monkeypatch, "claude-code").provider_request
    if warm:
        request = replace(request, warm_source=object())
    try:
        return await asyncio.wait_for(fork_cc_io.communicate_fork(
            process, await asyncio.to_thread(admit_fork, request), asyncio.Event(),
            kind=CHECKPOINT_KIND, spawned_at=time.monotonic(),
        ), 20)
    finally:
        assert process.returncode is not None, "the refused fork is still running"


@pytest.mark.parametrize("warm", [False, True])
async def test_an_early_exit_logs_its_code_and_stderr(monkeypatch, warnings, warm):
    with pytest.raises(ProviderForkRejected, match="exited before cold context admission") as refused:
        await _run(monkeypatch, _DIES, warm=warm)
    assert "No conversation" not in str(refused.value), "stderr reached the text a person reads"
    [line] = warnings
    assert f"source={'warm' if warm else 'cold'}" in line
    assert "exit_code=3" in line
    assert "No conversation {found}" in line


async def test_a_timeout_logs_what_the_process_had_printed(monkeypatch, warnings):
    monkeypatch.setattr(cold, "_CONTEXT_ADMISSION_TIMEOUT_S", 1.0)
    with pytest.raises(ProviderForkRejected, match="admission timed out"):
        await _run(monkeypatch, _SILENT)
    [line] = warnings
    assert "still starting" in line


async def test_stderr_larger_than_a_pipe_does_not_hold_the_launch(monkeypatch, warnings):
    """Unread, it blocked the process until the 30 s limit, which then blamed the wait."""
    with pytest.raises(ProviderForkRejected, match="exited before cold context admission"):
        await _run(monkeypatch, _NOISY)
    [line] = warnings
    assert "exit_code=4" in line
    assert "x" * 1_000_000 + "last words" in line


async def test_a_child_holding_stderr_open_does_not_hold_the_refusal(monkeypatch, warnings):
    monkeypatch.setattr(fork_cc_io, "_PROCESS_EXIT_TIMEOUT", 0.5)
    with pytest.raises(ProviderForkRejected, match="exited before cold context admission"):
        await _run(monkeypatch, _LEAVES_A_CHILD)
    [line] = warnings
    assert "exit_code=5" in line
    child = re.search(r"left child (\d+)\.", line)
    assert child, line
    os.kill(int(child[1]), signal.SIGKILL)  # raises if it had ended, so it still held stderr
