"""start_backend keeps the previous run's log as backend.log.1 (#3273). Runs the
real start_backend; only the port checks and the process start are stubbed."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.service_script_fixtures import REPO_ROOT, run_bash

START_STUBS = """
warn() { :; }
ok() { :; }
fail() { :; }
BACKEND_PORT=9999
source scripts/corsia.d/runtime.sh
require_port_served_by_this_checkout() { return 0; }
backend_listener_state() { printf down; }
backend_pids() { :; }
resolve_bind_host() { printf '127.0.0.1'; }
env() { printf 'run %s\\n' "$RUN"; }
"""


def _env(log: Path) -> dict[str, str]:
    return {"BACKEND_DIR": str(REPO_ROOT / "backend"), "BACKEND_LOG": str(log)}


def test_start_backend_keeps_the_previous_runs_log(tmp_path):
    log = tmp_path / "logs" / "backend.log"
    result = run_bash(
        START_STUBS
        + """
RUN=first start_backend
wait
RUN=second start_backend
wait
RUN=third start_backend
wait
""",
        env=_env(log),
    )
    assert result.returncode == 0, result.stderr
    assert log.read_text() == "run third\n"
    assert (log.parent / "backend.log.1").read_text() == "run second\n"
    assert sorted(p.name for p in log.parent.iterdir()) == [
        "backend.log",
        "backend.log.1",
    ]


@pytest.mark.parametrize("target_kind", ["file", "folder"])
def test_start_backend_never_writes_through_a_linked_previous_log(
    tmp_path, target_kind
):
    logs = tmp_path / "logs"
    logs.mkdir()
    target = tmp_path / "elsewhere"
    if target_kind == "file":
        target.write_text("keep me\n")
    else:
        target.mkdir()
    (logs / "backend.log.1").symlink_to(target)
    (logs / "backend.log").write_text("run old\n")
    result = run_bash(
        START_STUBS + "RUN=new start_backend\nwait\n", env=_env(logs / "backend.log")
    )
    assert result.returncode == 0, result.stderr
    if target_kind == "file":
        assert target.read_text() == "keep me\n"
    else:
        assert list(target.iterdir()) == []
    assert not (logs / "backend.log.1").is_symlink()
    assert (logs / "backend.log.1").read_text() == "run old\n"
