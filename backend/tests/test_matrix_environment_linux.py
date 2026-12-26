"""The Linux contract runner must refuse child-process TCP off the fixture port.

The macOS block has the same proof in ``test_matrix_environment.py``.
"""

from __future__ import annotations

import errno
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from tests.contract import matrix_backend
from tests.contract.matrix_environment import guarded_command

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Landlock is Linux only")


@pytest.mark.parametrize("child", [False, True], ids=["backend", "descendant"])
def test_guarded_process_reaches_the_fixture_port_but_no_other_listener(tmp_path, monkeypatch, child):
    """Use two real local endpoints: no live inference endpoint is ever contacted."""
    fixture_root = Path(__file__).parent / "fixtures" / "contract_isolation"
    monkeypatch.setattr(matrix_backend, "BACKEND_ROOT", fixture_root)
    # The probe app has no database and serves no authenticated route.
    monkeypatch.setattr(matrix_backend.IsolatedBackend, "_seed_accounts", lambda self: None)
    backend = matrix_backend.IsolatedBackend(tmp_path)
    with socket.socket() as unlisted:
        unlisted.bind(("127.0.0.1", 0))
        unlisted.listen()
        try:
            backend.boot(timeout=60)
            with httpx.Client(base_url=backend.base_url, trust_env=False) as client:
                allowed = client.post("/probe", json={"port": backend.port, "child": child})
                refused = client.post("/probe", json={"port": unlisted.getsockname()[1], "child": child})
            assert allowed.json() == {"errno": 0}
            assert refused.json() == {"errno": errno.EACCES}
        finally:
            backend.stop()


def test_guarded_process_cannot_listen_on_another_port():
    """A bind off the fixture port is refused, so no second service can open."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    program = (
        "import socket\n"
        "try:\n"
        "    socket.socket().bind(('127.0.0.1', 0))\n"
        "    print(0)\n"
        "except OSError as error:\n"
        "    print(error.errno)\n"
    )
    result = subprocess.run(
        guarded_command([sys.executable, "-c", program], port),
        capture_output=True, text=True, check=True, timeout=30,
    )
    assert result.stdout.strip() == str(errno.EACCES)
