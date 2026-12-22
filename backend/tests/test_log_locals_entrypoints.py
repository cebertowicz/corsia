"""Every program that can log through loguru formats tracebacks the way the server does.

A program is any Python file under backend/ or scripts/ with an ``if __name__ == "__main__"``
block or named ``__main__.py``. One that can load loguru, directly or through any import it can
reach, calls ``drop_traceback_locals()`` as it starts, before its own work. The list is derived from the code, so a new program,
or a new import in an old one, is covered without anyone remembering this file.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

import cli

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
MARKER = "synthetic-held-value-9c1d"
CALL = "drop_traceback_locals()"
_ANSI = re.compile(r"\x1b\[[0-9;]*m")

# Programs that can load loguru and do not call it, each with the reason that holds instead.
EXEMPT = {
    "backend/infra/agent_pool_child.py": "infra.agent_pool keeps only its 'worker error:' lines; the one search "
    "tools.web_keyless_search runs in it, and logs the stderr of, cannot load loguru (tested below)",
    "backend/core/onnx_subprocess.py": "it logs nothing through loguru and answers in frames; its interpreter may lack infra.log_format's uvicorn",
    "scripts/saved-login-fill-proof-backend.py": "it starts the server through main, which makes the call",
    "scripts/setup-proof-backend.py": "it starts the server through main, which makes the call",
    "scripts/speed_gate/harness.py": "it starts the server through main, which makes the call",
    "scripts/speed_gate/fixture_build.py": "it holds only rows it makes up, and takes the backend it loads as an argument",
}


def _main_block(tree: ast.Module) -> ast.If | None:
    for node in tree.body:
        if isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'":
            return node
    return None


def _programs() -> Iterator[str]:
    for path in sorted([*BACKEND.rglob("*.py"), *(REPO / "scripts").rglob("*")]):
        relative = path.relative_to(REPO)
        if relative.parts[1] == "tests" or any(part.startswith(".") for part in relative.parts) or not path.is_file():
            continue
        if path.suffix != ".py":  # a script may carry its interpreter in its first line instead
            with path.open("rb") as file:
                if b"python" not in file.readline():
                    continue
        source = path.read_text()
        if path.name == "__main__.py" or ("__main__" in source and _main_block(ast.parse(source))):
            yield relative.as_posix()


def _imported_names(path: Path) -> set[str]:
    # Outside backend/ a relative import names a file beside the program, which _module_file tries.
    package = path.relative_to(BACKEND).parent.parts if path.is_relative_to(BACKEND) else ()
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            parent = package[: len(package) - node.level + 1] if node.level else ()
            base = ".".join((*parent, *([node.module] if node.module else [])))
            names |= {base, *(f"{base}.{alias.name}" for alias in node.names)}
    return names


def _module_file(name: str, script_dir: Path) -> Path | None:
    for root in (BACKEND, script_dir):
        target = root.joinpath(*name.split("."))
        for candidate in (target / "__init__.py", target.with_suffix(".py")):
            if candidate.is_file():
                return candidate
    return None


def _can_load_loguru(program: Path, cache: dict[Path, set[str]]) -> bool:
    seen, queue = {program}, [program]
    while queue:
        path = queue.pop()
        names = cache.setdefault(path, _imported_names(path))
        if any(name.split(".")[0] == "loguru" for name in names):
            return True
        found = {module for name in names if (module := _module_file(name, program.parent))}
        queue += found - seen
        seen |= found
    return False


def _makes_the_call(node: ast.stmt) -> bool:
    """The call itself, or an ``if`` around it: cli.py skips it for the commands that load no installed package."""
    return CALL in [ast.unparse(inner) for inner in (node.body if isinstance(node, ast.If) else [node])]


def _calls_as_it_starts(program: Path) -> bool:
    """Whether the call is at the top level, or in the main block with only path setup and imports before it."""
    tree = ast.parse(program.read_text())
    block = _main_block(tree)
    if any(_makes_the_call(node) for node in tree.body if node is not block):
        return True
    for node in block.body if block else []:
        if _makes_the_call(node):
            return True
        if not isinstance(node, (ast.Import, ast.ImportFrom, ast.Assign)) and "sys.path" not in ast.unparse(node):
            return False
    return False


PROGRAMS = tuple(_programs())


def test_every_program_that_can_load_loguru_drops_frame_values() -> None:
    cache: dict[Path, set[str]] = {}
    can_log = {name for name in PROGRAMS if _can_load_loguru(REPO / name, cache)}
    calling = {name for name in PROGRAMS if _calls_as_it_starts(REPO / name)}

    assert can_log - calling == set(EXEMPT), (
        "call infra.log_locals.drop_traceback_locals() first in the program's __main__ block"
    )
    assert {"backend/main.py", "backend/cli.py", "scripts/bulletin-sign"} <= calling  # the walk found the programs people run


def test_the_pool_operation_whose_stderr_is_logged_cannot_load_loguru() -> None:
    """tools.web_keyless_search logs this child's stderr as it came, so nothing there may log a traceback."""
    assert not _can_load_loguru(BACKEND / "infra/agent_pool_keyless.py", {})


# Runs the program's own file up to and including its call, then logs a planted value instead of
# doing the program's work: some of them write to a database or start a server.
_DRIVER = """
import ast, sys
path, value = sys.argv[1:]
tree = ast.parse(open(path).read())
start = []
for node in tree.body:
    main_block = isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'"
    start += node.body if main_block else [node]
calls = [
    "drop_traceback_locals()" in [ast.unparse(inner) for inner in (node.body if isinstance(node, ast.If) else [node])]
    for node in start
]
tree.body = start[: calls.index(True) + 1]
sys.argv = [path]
exec(compile(tree, path, "exec"), {"__name__": "__main__", "__file__": path})

from loguru import logger

def handle(held):
    raise RuntimeError("failed with " + str(len([held])) + " value")

try:
    handle(value)
except RuntimeError:
    logger.exception("request failed")
"""


# main.py is left out: test_log_locals runs the real server app.
@pytest.mark.parametrize(
    "name", [name for name in PROGRAMS if name != "backend/main.py" and _calls_as_it_starts(REPO / name)]
)
def test_program_logs_a_traceback_without_frame_values(tmp_path: Path, name: str) -> None:
    driver = tmp_path / "driver.py"  # a file: loguru annotates only lines it can read the source of
    driver.write_text(_DRIVER)
    workspace, state = tmp_path / "workspace", tmp_path / "state"
    workspace.mkdir()
    state.mkdir()
    # A program under scripts/ starts with only its own folder on the path, and has to find backend/ itself.
    path = BACKEND if name.startswith("backend/") else (REPO / name).parent
    env = {**os.environ, "HOME": str(tmp_path / "home"), "PYTHONPATH": str(path), "CORSIA_WORKSPACE": str(workspace),
           "CORSIA_STATE_DIR": str(state), "CORSIA_TEST_MODE": "1", "CORSIA_ANALYTICS_DISABLE": "1"}

    result = subprocess.run([sys.executable, str(driver), str(REPO / name), MARKER], cwd=BACKEND, env=env,
                            capture_output=True, text=True, timeout=60)
    stderr = _ANSI.sub("", result.stderr)

    assert result.returncode == 0, stderr
    assert "request failed" in stderr and "in handle" in stderr
    assert "RuntimeError: failed with 1 value" in stderr
    assert MARKER not in stderr


_WITHOUT_LOGURU = "import runpy, sys; sys.modules['loguru'] = None; runpy.run_module('cli', run_name='__main__', alter_sys=True)"


def test_the_commands_before_a_workspace_run_where_loguru_is_not_installed(tmp_path: Path) -> None:
    env = {**os.environ, "HOME": str(tmp_path / "home"), "PYTHONPATH": str(BACKEND), "CORSIA_TEST_MODE": "1",
           "CORSIA_STATE_DIR": str(tmp_path / "state")}
    env.pop("CORSIA_WORKSPACE", None)
    (tmp_path / "home").mkdir()
    commands = {
        "init": (["--workspace", str(tmp_path / "workspace"), "--setup", "local"], 0),
        "setup": (["local"], 0),
        "bind-host": ([], 0),
        "remote-address": ([], 2),  # no database yet, which it says itself
    }
    assert set(commands) == cli._BOOTSTRAP_FREE

    for command, (words, expected) in commands.items():
        result = subprocess.run([sys.executable, "-c", _WITHOUT_LOGURU, command, *words], cwd=BACKEND, env=env,
                                capture_output=True, text=True, timeout=60)
        assert result.returncode == expected, (command, result.stderr)
        assert "Traceback" not in result.stderr, (command, result.stderr)
