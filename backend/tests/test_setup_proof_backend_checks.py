"""The setup proof backend's start checks are real checks, not ``assert`` statements.

Python strips ``assert`` under ``-O``, so a start check written as one does not run on an
interpreter started that way. The checks live in ``scripts/proof_start_checks.py``, which
``scripts/saved-login-fill-proof-backend.py`` uses too.

The first test only reads source, so it is safe on any version of it. The others run the script
under ``-O`` and rely on its checks to stop it before it binds a port. Written with ``assert``,
the same checks under ``-O`` refuse nothing and a server starts, so ``_run`` refuses to start a
script while it or the shared module still holds one.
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
CHECKS = REPO / "scripts" / "proof_start_checks.py"
LIVE_PORTS = {1956, 3000, 3001}


def _assert_lines() -> list[str]:
    return [
        f"{source.name}:{node.lineno}"
        for source in (SCRIPT, CHECKS)
        for node in ast.walk(ast.parse(source.read_text()))
        if isinstance(node, ast.Assert)
    ]


def test_source_holds_no_assert_node() -> None:
    """No ``assert`` in the script or its checks: every check survives ``python -O``."""
    asserts = _assert_lines()
    assert not asserts, f"assert still used at {asserts}"


def _run(*argv: str, **extra_env: str) -> subprocess.CompletedProcess[str]:
    """Run the script with -O, so a check that only exists as an assert would not run."""
    assert not _assert_lines(), f"not running {SCRIPT.name}: under -O its assert checks would not stop it"
    env = {**os.environ, 'CORSIA_TEST_MODE': '1', 'CORSIA_ANALYTICS_DISABLE': '1', 'PYTHONDONTWRITEBYTECODE': '1',
           **extra_env}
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


def test_runtime_outside_the_root_is_refused(tmp_path: Path) -> None:
    """A workspace and state outside --root stop the run after the backend resolves them."""
    home, workspace, state = tmp_path / 'home', tmp_path / 'workspace', tmp_path / 'state'
    for folder in (home, workspace, state):
        folder.mkdir()
    # Not created, and never a parent of tmp_path even where tmp_path itself sits under /tmp.
    root = Path('/tmp').resolve() / 'corsia-setup-proof-check-isolation'
    result = _run('--root', str(root), '--port', '0', HOME=str(home), CORSIA_WORKSPACE=str(workspace),
                  CORSIA_STATE_DIR=str(state))
    assert result.returncode != 0, result.stdout
    assert 'SETUP_PROOF_REFUSED runtime isolation failed' in result.stderr
