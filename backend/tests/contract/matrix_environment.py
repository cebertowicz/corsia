"""Fail-closed, inference-free subprocess environment for the contract matrix.

Seatbelt (macOS) and Landlock (Linux) restrictions are inherited by subprocesses,
unlike a Python socket mock. On macOS only the exact loopback fixture endpoint is
reachable. On Linux TCP bind and connect are limited to the fixture port number.
Either way, other loopback TCP services can't be reached.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def isolated_environment(root: Path, workspace: Path, state: Path) -> dict[str, str]:
    """Build an allowlisted environment without ambient provider/config/proxy state."""
    homes = {name: root / name for name in ("home", "codex", "claude", "cache", "tmp")}
    for path in homes.values():
        path.mkdir(parents=True, exist_ok=True)
    environment = {
        "PATH": os.pathsep.join((str(Path(sys.executable).parent), "/opt/homebrew/bin", "/usr/bin", "/bin")),
        "HOME": str(homes["home"]),
        "CODEX_HOME": str(homes["codex"]),
        "CLAUDE_CONFIG_DIR": str(homes["claude"]),
        "XDG_CACHE_HOME": str(homes["cache"]),
        "TMPDIR": str(homes["tmp"]),
        "CORSIA_WORKSPACE": str(workspace),
        "CORSIA_STATE_DIR": str(state),
        "CORSIA_TEST_MODE": "1",
        "CORSIA_ANALYTICS_DISABLE": "1",
        "CORSIA_E2E_MOCK": "1",
        "LITELLM_LOCAL_MODEL_COST_MAP": "true",
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if runner_tracking_id := os.environ.get("RUNNER_TRACKING_ID"):
        environment["RUNNER_TRACKING_ID"] = runner_tracking_id
    return environment


def guarded_command(arguments: list[str], fixture_port: int) -> list[str]:
    """Deny network access before Python/app imports and in every descendant."""
    if not 1 <= fixture_port <= 65535:
        raise ValueError("Contract matrix requires an allocated fixture port")
    if sys.platform == "linux":
        guard = Path(__file__).with_name("linux_network_guard.py")
        # -I -S: this interpreter runs no startup file from the environment before the rules apply.
        return [sys.executable, "-I", "-S", str(guard), str(fixture_port), *arguments]
    sandbox = Path("/usr/bin/sandbox-exec")
    if sys.platform != "darwin" or not sandbox.is_file():
        raise RuntimeError("Contract matrix requires macOS sandbox-exec or Linux Landlock; refusing unguarded inference")
    endpoint = f"localhost:{fixture_port}"
    profile = (
        "(version 1)(allow default)(deny network*)"
        f'(allow network-bind (local ip "{endpoint}"))'
        f'(allow network-inbound (local ip "{endpoint}"))'
        f'(allow network-outbound (remote ip "{endpoint}"))'
    )
    return [str(sandbox), "-p", profile, *arguments]
