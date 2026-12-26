"""The setup proof backend's start checks are real checks, not ``assert`` statements.

Python strips ``assert`` under ``-O``, so a start check written as one does not run on an
interpreter started that way. The sibling harness ``scripts/saved-login-fill-proof-backend.py``
already uses an explicit check for the same job; this keeps this script in line with it.

The first two tests only read the script's source, so they are safe on any version of it. The
others run the script under ``-O`` and rely on its checks to stop it before it imports the backend
or binds a port. Written with ``assert``, the same script under ``-O`` refuses nothing and starts
a server, so ``_run`` refuses to start a script that still holds one.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
SCRIPT = REPO / "scripts" / "setup-proof-backend.py"
LIVE_PORTS = {1956, 3000, 3001}


def _tree() -> ast.Module:
    return ast.parse(SCRIPT.read_text())


def _assert_lines() -> list[int]:
    return [node.lineno for node in ast.walk(_tree()) if isinstance(node, ast.Assert)]


def test_source_holds_no_assert_node() -> None:
    """No ``assert`` in the script: every check survives ``python -O``."""
    asserts = _assert_lines()
    assert not asserts, f"{SCRIPT.name} still uses assert at line(s) {asserts}"


def test_live_ports_include_the_web_port() -> None:
    """The refused ports are named in one set, and 3000 is in it."""
    for node in ast.walk(_tree()):
        if not isinstance(node, ast.Assign) or not any(
            isinstance(target, ast.Name) and target.id == "_LIVE_PORTS" for target in node.targets
        ):
            continue
        values = {element.value for element in node.value.elts if isinstance(element, ast.Constant)}
        assert values == LIVE_PORTS, f"_LIVE_PORTS is {sorted(values)}, expected {sorted(LIVE_PORTS)}"
        break
    else:
        raise AssertionError(f"{SCRIPT.name} names no _LIVE_PORTS set of refused ports")


def _run(*argv: str) -> subprocess.CompletedProcess[str]:
    """Run the script with -O, so a check that only exists as an assert would not run."""
    assert not _assert_lines(), f"not running {SCRIPT.name}: under -O its assert checks would not stop it"
    env = {**os.environ, 'CORSIA_TEST_MODE': '1', 'CORSIA_ANALYTICS_DISABLE': '1', 'PYTHONDONTWRITEBYTECODE': '1'}
    return subprocess.run([sys.executable, '-O', str(SCRIPT), *argv], capture_output=True, text=True,
                          timeout=60, cwd=str(REPO), env=env)


def test_root_outside_tmp_is_refused() -> None:
    """A root outside /tmp stops the run before the backend is loaded or a port is bound."""
    # pytest's tmp_path can itself sit under /tmp on macOS, so the root is a folder under the home
    # directory instead. It is deliberately not created: the script only resolves what it is given.
    root = (Path.home() / 'corsia-setup-proof-check-not-under-tmp').resolve()
    assert not root.is_relative_to(Path('/tmp').resolve()), 'this test needs a root outside /tmp'
    result = _run('--root', str(root), '--port', '0')
    assert result.returncode != 0, result.stdout
    assert 'SETUP_PROOF_REFUSED proof root must be under /tmp' in result.stderr


@pytest.mark.parametrize('port', sorted(LIVE_PORTS))
def test_live_port_is_refused(port: int) -> None:
    """Every live port is refused, and refused before anything is imported or bound."""
    result = _run('--root', str(Path('/tmp').resolve() / f'corsia-setup-proof-check-{port}'), '--port', str(port))
    assert result.returncode != 0, result.stdout
    assert 'SETUP_PROOF_REFUSED live port refused' in result.stderr
