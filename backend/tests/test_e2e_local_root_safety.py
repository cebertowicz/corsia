"""scripts/e2e-local never deletes or creates a root it cannot prove is its own.

Every case runs the real script from a throwaway copy of the repo layout, with
a disposable HOME and ``lsof``/``kill``/``curl`` shims, so no real port,
workspace or state root is ever discovered, killed, booted or written. The
shims record each call: ``lsof`` reports a listener that does not exist and
``kill`` only writes down what it was asked to stop, so a refused run can be
shown to have looked for no listener and stopped none. The ``curl`` shim
answers every health probe, which ends an accepted run at the script's own
stale-listener exit, immediately after workspace prep.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PREP_DONE = "stale listener"


class Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.repo = tmp_path / "repo"
        self.home = tmp_path / "home"
        self.shims = tmp_path / "shims"
        (self.repo / "scripts").mkdir(parents=True)
        shutil.copy2(REPO_ROOT / "scripts" / "e2e-local", self.repo / "scripts" / "e2e-local")
        shutil.copytree(REPO_ROOT / "scripts" / "corsia.d", self.repo / "scripts" / "corsia.d")
        (self.repo / "backend").symlink_to(REPO_ROOT / "backend")
        (self.repo / "frontend").mkdir()
        self.home.mkdir()
        self.shims.mkdir()
        self.port_log = tmp_path / "port-calls.log"
        self.shim("lsof", f'echo "lsof $*" >> "{self.port_log}"\necho 999999')
        self.shim("kill", f'echo "kill $*" >> "{self.port_log}"')
        self.shim("curl", f'echo "curl $*" >> "{self.port_log}"\nexit 0')
        # Real pkill would signal processes outside the test. The shim records each call and
        # answers "nothing of ours is left" (exit 1), which is every clean run, unless a case
        # asks for a match (exit 0) or for a look that could not happen (exit >= 2).
        self.pkill_log = tmp_path / "pkill-calls.log"
        self.shim("pkill", f'echo "pkill $*" >> "{self.pkill_log}"\n'
                           'if [ -n "${E2E_PKILL_RC:-}" ]; then exit "$E2E_PKILL_RC"; fi\n'
                           '[ -n "${E2E_PKILL_FOUND:-}" ] && exit 0\nexit 1')
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, env=self.env())

    def shim(self, name: str, body: str) -> Path:
        path = self.shims / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    def env(self, **extra: str) -> dict[str, str]:
        return {
            "PATH": f"{self.shims}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(self.home),
            "CORSIA_E2E_MOCK": "1",
            "CORSIA_E2E_PYTHON": sys.executable,
            "PYTHONDONTWRITEBYTECODE": "1",
            **extra,
        }

    def run(self, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(self.repo / "scripts" / "e2e-local"), *args],
            env=self.env(**extra), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=60,
        )

    def default_root(self, name: str) -> Path:
        return self.repo / "frontend" / ".qa" / name

    def port_calls(self) -> str:
        return self.port_log.read_text(encoding="utf-8") if self.port_log.exists() else ""

    def pkill_calls(self) -> list[str]:
        return self.pkill_log.read_text(encoding="utf-8").splitlines() if self.pkill_log.exists() else []


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def _output(result: subprocess.CompletedProcess[str]) -> str:
    return result.stdout + result.stderr


def _profile_flag(state: Path) -> str:
    """The one thing a browser of this run carries: its saved-profile root, as a flag."""
    return f"--user-data-dir={state}/browser-profile"


def _assert_refused(harness: Harness, result: subprocess.CompletedProcess[str]) -> None:
    """A refused run stops before it looks for, or stops, anything on the port."""
    assert result.returncode != 0
    assert "refusing" in _output(result), _output(result)
    assert PREP_DONE not in _output(result)
    assert harness.port_calls() == ""
    assert harness.pkill_calls() == []


@pytest.mark.parametrize("variable", ["CORSIA_E2E_WORKSPACE", "CORSIA_E2E_STATE_DIR"])
def test_a_caller_root_with_content_is_refused_and_left_intact(harness: Harness, variable: str):
    root = harness.tmp / "caller-root"
    root.mkdir()
    sentinel = root / "keep.txt"
    sentinel.write_text("not disposable", encoding="utf-8")

    result = harness.run(**{variable: str(root)})

    assert sentinel.read_text(encoding="utf-8") == "not disposable", _output(result)
    _assert_refused(harness, result)
    assert not (harness.repo / "frontend" / ".qa").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any directory")
def test_a_caller_root_that_cannot_be_read_is_not_taken_for_empty(harness: Harness):
    root = harness.tmp / "unreadable"
    root.mkdir()
    (root / "keep.txt").write_text("not disposable", encoding="utf-8")
    root.chmod(0o000)
    try:
        result = harness.run(CORSIA_E2E_WORKSPACE=str(root), CORSIA_E2E_STATE_DIR=str(harness.tmp / "state"))
    finally:
        root.chmod(0o700)

    assert (root / "keep.txt").exists()
    _assert_refused(harness, result)
    assert not (harness.tmp / "state").exists()


def test_a_symlinked_caller_root_is_refused_and_its_target_left_intact(harness: Harness):
    target = harness.tmp / "real-tree"
    target.mkdir()
    sentinel = target / "keep.txt"
    sentinel.write_text("not disposable", encoding="utf-8")
    link = harness.tmp / "link"
    link.symlink_to(target)

    result = harness.run(CORSIA_E2E_WORKSPACE=str(link), CORSIA_E2E_STATE_DIR=str(harness.tmp / "state"))

    assert sentinel.exists() and link.is_symlink(), _output(result)
    _assert_refused(harness, result)
    assert not (harness.tmp / "state").exists()


@pytest.mark.parametrize("layout", ["equal", "state-inside-workspace", "workspace-inside-state"])
def test_overlapping_roots_are_refused_before_anything_is_created(harness: Harness, layout: str):
    outer = harness.tmp / "outer"
    inner = outer / "inner"
    workspace, state = {
        "equal": (outer, outer),
        "state-inside-workspace": (outer, inner),
        "workspace-inside-state": (inner, outer),
    }[layout]

    result = harness.run(CORSIA_E2E_WORKSPACE=str(workspace), CORSIA_E2E_STATE_DIR=str(state))

    _assert_refused(harness, result)
    assert not outer.exists()


def test_a_root_the_backend_guard_refuses_is_never_created(harness: Harness):
    """No bootstrap config under the disposable HOME, so a HOME-contained workspace is refused."""
    workspace = harness.home / "workspace"
    state = harness.tmp / "state"

    result = harness.run(CORSIA_E2E_WORKSPACE=str(workspace), CORSIA_E2E_STATE_DIR=str(state))

    assert not workspace.exists(), _output(result)
    assert not state.exists()
    _assert_refused(harness, result)


def test_owned_mode_refuses_non_http_listener_before_provisioning(harness: Harness):
    workspace = harness.tmp / "workspace"
    state = harness.tmp / "state"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        result = harness.run(
            CORSIA_E2E_OWNED_PROCESSES_ONLY="1", CORSIA_E2E_BACKEND_PORT=str(port),
            CORSIA_E2E_WORKSPACE=str(workspace), CORSIA_E2E_STATE_DIR=str(state),
        )
        assert result.returncode != 0
        assert "backend port" in _output(result)
        assert not workspace.exists() and not state.exists()
        assert harness.port_calls() == ""
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass


def test_owned_mode_cleanup_never_sweeps_listener(harness: Harness):
    # Extract and execute the actual lifecycle functions, with an explicitly
    # started child and an unrelated real listener present during cleanup.
    script = (harness.repo / "scripts" / "e2e-local").read_text(encoding="utf-8")
    functions = script[script.index("cleanup() {"):script.index("\nREUSE=0")]
    fake_python = harness.shim("backend-child", "exec sleep 60")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        command = functions + '''
boot_backend "$WORKSPACE" "$BOOT_LOG"
child=$BOOT_PID
kill_backend
if kill -0 "$child" 2>/dev/null; then exit 10; fi
boot_backend "$WORKSPACE" "$BOOT_LOG"
child=$BOOT_PID
cleanup
if kill -0 "$child" 2>/dev/null; then exit 11; fi
'''
        result = subprocess.run(
            ["bash", "-c", command], env=harness.env(
                OWNED_PROCESSES_ONLY="1", REPO_ROOT=str(harness.repo),
                VENV_PY=str(fake_python), WORKSPACE=str(harness.tmp),
                STATE_ROOT=str(harness.tmp), BOOT_PORT=str(port),
                BOOT_LOG=str(harness.tmp / "boot.log"),
            ), capture_output=True, text=True, timeout=15,
        )
        assert result.returncode == 0, _output(result)
        assert harness.port_calls() == ""
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass


def test_an_accepted_run_stops_a_browser_still_running_on_its_own_profile_root(harness: Harness):
    """#3517: a browser this run started never outlives it, whoever failed to close it."""
    workspace = harness.tmp / "workspace"
    state = harness.tmp / "state"

    result = harness.run(E2E_PKILL_FOUND="1", CORSIA_E2E_WORKSPACE=str(workspace),
                         CORSIA_E2E_STATE_DIR=str(state))

    assert PREP_DONE in _output(result), _output(result)
    # Ordered first so Chrome flushes the saved sign-in, then the signal a browser wedged
    # behind a hung renderer cannot ignore. The pattern names the browser's own flag on this
    # run's profile root - never the bare path, which other processes carry too.
    assert harness.pkill_calls() == [f"pkill -f -- {_profile_flag(state)}",
                                     f"pkill -KILL -f -- {_profile_flag(state)}"]


def test_the_sweep_targets_the_browser_flag_and_escapes_the_path(harness: Harness):
    """A process that only holds the path in its argv is not a browser, and a path is not a regex."""
    workspace = harness.tmp / "workspace"
    # A caller-supplied root with regular-expression characters in it.
    state = harness.tmp / "state.run+1"

    result = harness.run(E2E_PKILL_FOUND="1", CORSIA_E2E_WORKSPACE=str(workspace),
                         CORSIA_E2E_STATE_DIR=str(state))

    assert PREP_DONE in _output(result), _output(result)
    pattern = harness.pkill_calls()[0].removeprefix("pkill -f -- ")
    assert pattern == rf"--user-data-dir={harness.tmp}/state\.run\+1/browser-profile"
    # pkill searches this expression over the whole command line, so judge it the same way:
    # every Chrome shape matches, and nothing that merely carries the path does.
    must_match = [
        f"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome "
        f"--user-data-dir={state}/browser-profile/e2e --remote-debugging-port=9333",
        f"/Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Helper "
        f"(Renderer).app/Contents/MacOS/Google Chrome Helper (Renderer) --type=renderer "
        f"--user-data-dir={state}/browser-profile/e2e",
    ]
    must_not_match = [
        f"bash -c CORSIA_E2E_STATE_DIR={state} scripts/e2e-local",      # the launcher's shell
        f"tail -f {state}/backend-boot.log",                            # a log reader
        f"Google Chrome --user-data-dir={state}2/browser-profile/e2e",  # a sibling root
    ]
    for argv in must_match:
        assert re.search(pattern, argv), argv
    for argv in must_not_match:
        assert not re.search(pattern, argv), argv


def test_a_sweep_that_cannot_look_says_so_once_and_leaves_the_run_alone(harness: Harness):
    """Only exit 1 means nothing of ours is left; exit >= 2 means pkill could not look."""
    workspace = harness.tmp / "workspace"
    state = harness.tmp / "state"

    blind = harness.run(E2E_PKILL_RC="3", CORSIA_E2E_WORKSPACE=str(workspace),
                        CORSIA_E2E_STATE_DIR=str(state))

    assert PREP_DONE in _output(blind), _output(blind)
    assert blind.stderr.count(f"could not look for leftover browsers under {state}; "
                              "they were not checked") == 1, blind.stderr
    # It looked once, could not, and so killed nothing by hand either.
    assert harness.pkill_calls() == [f"pkill -f -- {_profile_flag(state)}"]
    # The run's own result is the script's refusal to boot on a stale listener, unchanged by
    # the blind sweep.
    harness.pkill_log.unlink()
    seen = harness.run(E2E_PKILL_RC="1", CORSIA_E2E_WORKSPACE=str(workspace),
                       CORSIA_E2E_STATE_DIR=str(state))
    assert seen.returncode == blind.returncode, (_output(seen), _output(blind))
    assert "could not look for leftover browsers" not in seen.stderr, seen.stderr


def test_a_clean_run_stops_no_browser_and_waits_for_nothing(harness: Harness):
    """The backend closed its own browser: the sweep looks once, finds nothing, and leaves."""
    workspace = harness.tmp / "workspace"
    state = harness.tmp / "state"

    result = harness.run(CORSIA_E2E_WORKSPACE=str(workspace), CORSIA_E2E_STATE_DIR=str(state))

    assert PREP_DONE in _output(result), _output(result)
    assert harness.pkill_calls() == [f"pkill -f -- {_profile_flag(state)}"]


def test_owned_mode_still_stops_its_own_browser_without_sweeping_a_listener(harness: Harness):
    # Owned mode is the contact-sheet path that leaked nine browsers on Nov 28: it must
    # sweep its own state root while still refusing to touch anything by port.
    script = (harness.repo / "scripts" / "e2e-local").read_text(encoding="utf-8")
    functions = script[script.index("cleanup() {"):script.index("\nREUSE=0")]
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        result = subprocess.run(
            ["bash", "-c", functions + "\ncleanup\n"], env=harness.env(
                OWNED_PROCESSES_ONLY="1", E2E_PKILL_FOUND="1", REPO_ROOT=str(harness.repo),
                VENV_PY=sys.executable, WORKSPACE=str(harness.tmp / "ws"),
                STATE_ROOT=str(harness.tmp / "state"), BOOT_PORT=str(port),
                BOOT_LOG=str(harness.tmp / "boot.log"),
            ), capture_output=True, text=True, timeout=15,
        )
        assert result.returncode == 0, _output(result)
        assert harness.pkill_calls() == [f"pkill -f -- {_profile_flag(harness.tmp / 'state')}",
                                        f"pkill -KILL -f -- {_profile_flag(harness.tmp / 'state')}"]
        assert harness.port_calls() == ""
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass


def test_owned_mode_prepares_free_port_without_sweeping(harness: Harness):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    result = harness.run(
        CORSIA_E2E_OWNED_PROCESSES_ONLY="1", CORSIA_E2E_BACKEND_PORT=str(port),
        CORSIA_E2E_WORKSPACE=str(harness.tmp / "workspace"),
        CORSIA_E2E_STATE_DIR=str(harness.tmp / "state"),
    )
    assert PREP_DONE in _output(result), _output(result)
    assert "lsof" not in harness.port_calls()
    assert "kill" not in harness.port_calls()


def test_fresh_caller_roots_are_prepared(harness: Harness):
    workspace = harness.tmp / "fresh" / "workspace"
    state = harness.tmp / "fresh" / "state"
    state.mkdir(parents=True)

    result = harness.run(CORSIA_E2E_WORKSPACE=str(workspace), CORSIA_E2E_STATE_DIR=str(state))

    assert PREP_DONE in _output(result), _output(result)
    assert "refusing" not in _output(result)
    assert workspace.is_dir() and state.is_dir()
    # An accepted run owns the port: it sweeps before boot and again on exit.
    assert harness.port_calls().count("lsof -ti:3110") == 2
    assert harness.port_calls().count("kill 999999") == 2


def test_the_default_roots_are_recreated_empty(harness: Harness):
    stale = harness.default_root("e2e-workspace") / "stale.txt"
    stale.parent.mkdir(parents=True)
    stale.write_text("previous run", encoding="utf-8")

    result = harness.run()

    assert PREP_DONE in _output(result), _output(result)
    assert not stale.exists()
    assert harness.default_root("e2e-workspace").is_dir() and harness.default_root("e2e-state").is_dir()


@pytest.mark.parametrize("redirected", ["parent", "root"])
def test_a_redirected_default_root_never_deletes_the_tree_it_points_at(harness: Harness, redirected: str):
    foreign = harness.tmp / "foreign"
    if redirected == "parent":
        sentinel = foreign / "e2e-workspace" / "keep.txt"
        sentinel.parent.mkdir(parents=True)
        (harness.repo / "frontend" / ".qa").symlink_to(foreign)
    else:
        sentinel = foreign / "keep.txt"
        foreign.mkdir()
        (harness.repo / "frontend" / ".qa").mkdir()
        harness.default_root("e2e-workspace").symlink_to(foreign)
    sentinel.write_text("not disposable", encoding="utf-8")

    result = harness.run()

    assert sentinel.read_text(encoding="utf-8") == "not disposable", _output(result)
    _assert_refused(harness, result)


def test_a_checkout_whose_frontend_leads_elsewhere_writes_nothing_there(harness: Harness):
    """``.qa`` does not exist yet, so only the path above it shows the redirect."""
    foreign = harness.tmp / "foreign-frontend"
    foreign.mkdir()
    (harness.repo / "frontend").rmdir()
    (harness.repo / "frontend").symlink_to(foreign)

    result = harness.run()

    assert not (foreign / ".qa").exists(), _output(result)
    _assert_refused(harness, result)


def test_reuse_neither_deletes_nor_demands_fresh_roots(harness: Harness):
    workspace = harness.tmp / "reused" / "workspace"
    state = harness.tmp / "reused" / "state"
    workspace.mkdir(parents=True)
    state.mkdir()
    sentinel = state / "corsia.db"
    sentinel.write_text("existing run", encoding="utf-8")
    # Drain stdin like the real CLI's --password-stdin: a shim that exits
    # unread can SIGPIPE the password writer, which pipefail turns into a
    # failed provision depending on scheduling.
    python = harness.shim("fake-python", "cat > /dev/null\necho token-for-reuse")

    result = harness.run(
        "--reuse", CORSIA_E2E_PYTHON=str(python),
        CORSIA_E2E_WORKSPACE=str(workspace), CORSIA_E2E_STATE_DIR=str(state),
    )

    assert sentinel.read_text(encoding="utf-8") == "existing run"
    assert "refusing" not in _output(result), _output(result)
    assert "Playwright is not installed" in _output(result)
    assert harness.port_calls() == ""


@pytest.mark.parametrize(
    ("args", "npm_args"),
    [
        ((), ["run", "e2e"]),
        (("--grep", "chat send"), ["run", "e2e", "--", "--grep", "chat send"]),
        (("--shard=2/3",), ["run", "e2e", "--", "--shard=2/3"]),
        (("--grep", "chat", "--shard=2/3"), ["run", "e2e", "--", "--grep", "chat", "--shard=2/3"]),
    ],
)
def test_playwright_arguments_follow_one_npm_separator(harness: Harness, args: tuple[str, ...], npm_args: list[str]):
    """CI's shard split depends on ``--shard`` reaching Playwright, not npm."""
    workspace = harness.tmp / "reused" / "workspace"
    state = harness.tmp / "reused" / "state"
    workspace.mkdir(parents=True)
    state.mkdir()
    (harness.repo / "frontend" / "node_modules" / "@playwright").mkdir(parents=True)
    playwright = harness.repo / "frontend" / "node_modules" / ".bin" / "playwright"
    playwright.parent.mkdir()
    playwright.write_text("#!/bin/sh\n", encoding="utf-8")
    playwright.chmod(0o755)
    npm_log = harness.tmp / "npm-calls.log"
    harness.shim("npm", f'printf "%s\\n" "$@" >> "{npm_log}"')
    python = harness.shim("fake-python", "cat > /dev/null\necho token-for-reuse")

    result = harness.run(
        "--reuse", *args, CORSIA_E2E_PYTHON=str(python),
        CORSIA_E2E_WORKSPACE=str(workspace), CORSIA_E2E_STATE_DIR=str(state),
    )

    assert result.returncode == 0, _output(result)
    assert npm_log.read_text(encoding="utf-8").splitlines() == npm_args
