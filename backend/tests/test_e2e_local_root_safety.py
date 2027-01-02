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
        # Nothing here may signal a process the test did not start: pkill is refused
        # loudly rather than shimmed into silence.
        self.shim("pkill", 'echo "unexpected pkill $*" >&2\nexit 99')
        # The browser sweep is a call through the run's own Python. This wrapper records
        # that one call (script and profile) and answers on request; every other call goes
        # to the real interpreter, so the script's own guards and provisioning are unchanged.
        self.sweep_log = tmp_path / "sweep-calls.log"
        self.sweep_python = self.shim(
            "sweep-python",
            'if [ "$(basename "${1:-}")" = "stop-run-browsers" ]; then'
            f' echo "python $* roots=[test=$CORSIA_TEST_MODE workspace=$CORSIA_WORKSPACE'
            f' state=$CORSIA_STATE_DIR]" >> "{self.sweep_log}";'
            f' [ -z "${{E2E_STOP_MESSAGE:-}}" ] || printf "%s\\n" "$E2E_STOP_MESSAGE" >&2;'
            f' exit "${{E2E_STOP_RC:-0}}"; fi\n'
            f'exec "{sys.executable}" "$@"')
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
            "CORSIA_E2E_PYTHON": str(self.sweep_python),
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

    def sweep_calls(self) -> list[str]:
        return self.sweep_log.read_text(encoding="utf-8").splitlines() if self.sweep_log.exists() else []


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def _output(result: subprocess.CompletedProcess[str]) -> str:
    return result.stdout + result.stderr


def _profile(state: Path) -> str:
    """The saved sign-in path of the account this run provisions, under its own state root."""
    return f"{state}/browser-profile/e2e"


def _load_sweep():
    """scripts/stop-run-browsers as a module: it has no .py extension by repo convention."""
    from importlib.machinery import SourceFileLoader
    from importlib.util import module_from_spec, spec_from_loader

    path = REPO_ROOT / "scripts" / "stop-run-browsers"
    name = "stop_run_browsers"
    loader = SourceFileLoader(name, str(path))
    spec = spec_from_loader(name, loader)
    module = module_from_spec(spec)
    loader.exec_module(module)
    return module


def _assert_refused(harness: Harness, result: subprocess.CompletedProcess[str]) -> None:
    """A refused run stops before it looks for, or stops, anything on the port."""
    assert result.returncode != 0
    assert "refusing" in _output(result), _output(result)
    assert PREP_DONE not in _output(result)
    assert harness.port_calls() == ""
    assert harness.sweep_calls() == []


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
    # The same interpreter is asked to boot the backend and to sweep the profile, so the
    # fake answers the sweep at once and sleeps only when it is asked to boot.
    fake_python = harness.shim("backend-child", 'if [ "$(basename "${1:-}")" = "stop-run-browsers" ]'
                                                ' then exit 0; fi\nexec sleep 60')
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
                OWNED_PROCESSES_ONLY="1", E2E_ACCOUNT="e2e", REPO_ROOT=str(harness.repo),
                SCRIPT_DIR=str(harness.repo / "scripts"),
                VENV_PY=str(fake_python), WORKSPACE=str(harness.tmp),
                STATE_ROOT=str(harness.tmp), BOOT_PORT=str(port),
                BOOT_LOG=str(harness.tmp / "boot.log"),
            ), capture_output=True, text=True, timeout=15,
        )
        assert result.returncode == 0, _output(result)
        assert harness.port_calls() == ""
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass


def test_an_accepted_run_stops_a_browser_left_on_its_own_profile(harness: Harness):
    """#3517: a browser this run started never outlives it, whoever failed to close it."""
    workspace = harness.tmp / "workspace"
    state = harness.tmp / "state"

    result = harness.run(CORSIA_E2E_WORKSPACE=str(workspace), CORSIA_E2E_STATE_DIR=str(state))

    assert PREP_DONE in _output(result), _output(result)
    # The browser owner's own orphan recovery, named by this run's saved-profile path and
    # nothing else: not the state root, not a port, not a substring of a command line.
    assert harness.sweep_calls() == [
        f"python {harness.repo / 'scripts' / 'stop-run-browsers'} e2e"
        f" roots=[test=1 workspace={workspace} state={state}]"]
    assert "were not checked" not in _output(result), _output(result)


def test_successful_sweep_preserves_visible_window_message(harness: Harness):
    message = "a visible browser window was left open for the person"
    result = harness.run(E2E_STOP_MESSAGE=message, CORSIA_E2E_WORKSPACE=str(harness.tmp / "ws"),
                         CORSIA_E2E_STATE_DIR=str(harness.tmp / "state"))
    assert message in result.stderr


def test_sweep_without_account_reports_not_checked(capsys):
    sweep = _load_sweep()
    assert sweep.main(["stop-run-browsers"]) != 0
    assert "were not checked" in capsys.readouterr().err


def test_a_sweep_that_cannot_finish_says_the_browsers_were_not_checked(harness: Harness):
    """A non-zero sweep is 'did not look', never silently taken for 'found nothing'."""
    workspace = harness.tmp / "workspace"
    state = harness.tmp / "state"

    failed = harness.run(E2E_STOP_RC="1", CORSIA_E2E_WORKSPACE=str(workspace),
                         CORSIA_E2E_STATE_DIR=str(state))

    assert PREP_DONE in _output(failed), _output(failed)
    assert failed.stderr.count(
        f"leftover browsers under {state}/browser-profile were not checked") == 1, failed.stderr
    assert harness.sweep_calls() == [
        f"python {harness.repo / 'scripts' / 'stop-run-browsers'} e2e"
        f" roots=[test=1 workspace={workspace} state={state}]"]
    # One line, and the run's own result is what it was without the failed sweep.
    assert failed.stderr.count("were not checked") == 1, failed.stderr
    harness.sweep_log.unlink()
    seen = harness.run(CORSIA_E2E_WORKSPACE=str(workspace), CORSIA_E2E_STATE_DIR=str(state))
    assert seen.returncode == failed.returncode, (_output(seen), _output(failed))
    assert "were not checked" not in _output(seen), _output(seen)


def test_owned_mode_still_stops_its_own_browser_without_sweeping_a_listener(harness: Harness):
    # Owned mode is the contact-sheet path that leaked nine browsers on Nov 28: it must
    # sweep its own profile while still refusing to touch anything by port.
    script = (harness.repo / "scripts" / "e2e-local").read_text(encoding="utf-8")
    functions = script[script.index("cleanup() {"):script.index("\nREUSE=0")]
    state = harness.tmp / "state"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        result = subprocess.run(
            ["bash", "-c", functions + "\ncleanup\n"], env=harness.env(
                OWNED_PROCESSES_ONLY="1", E2E_ACCOUNT="e2e", REPO_ROOT=str(harness.repo),
                SCRIPT_DIR=str(harness.repo / "scripts"),
                VENV_PY=str(harness.sweep_python), WORKSPACE=str(harness.tmp / "ws"),
                STATE_ROOT=str(state), BOOT_PORT=str(port),
                BOOT_LOG=str(harness.tmp / "boot.log"),
            ), capture_output=True, text=True, timeout=15,
        )
        assert result.returncode == 0, _output(result)
        assert harness.sweep_calls() == [
            f"python {harness.repo / 'scripts' / 'stop-run-browsers'} e2e"
            f" roots=[test=1 workspace={harness.tmp / 'ws'} state={state}]"]
        assert harness.port_calls() == ""
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass


def test_the_sweep_resolves_a_symlinked_state_root_as_the_backend_does(harness: Harness):
    """The leaked browsers carried /private/tmp profiles: the path Chrome is given has every
    symlink resolved, so the sweep must look for that string and not the one typed in."""
    real = harness.tmp / "real" / "state"
    real.mkdir(parents=True)
    alias = harness.tmp / "tmpalias"  # stands in for the /tmp -> /private/tmp link
    typed = alias / "state"
    alias.symlink_to(harness.tmp / "real", target_is_directory=True)

    def run(*args: str) -> str:
        done = subprocess.run(
            [sys.executable, *args],
            env={"PATH": os.environ["PATH"], "HOME": str(harness.home),
                 "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(REPO_ROOT / "backend"),
                 "CORSIA_TEST_MODE": "1", "CORSIA_WORKSPACE": str(harness.tmp / "ws"),
                 "CORSIA_STATE_DIR": str(typed)},
            capture_output=True, text=True, timeout=120,
        )
        assert done.returncode == 0, _output(done)
        return done.stdout.strip()

    # The oracle is the value the backend itself boots with, and therefore the root of the
    # --user-data-dir it hands Chrome - not a path this test assembles the way the sweep does.
    backend_state_root = run("-c", "import infra.config as c; print(c.STATE_ROOT)")
    checked = run(str(REPO_ROOT / "scripts" / "stop-run-browsers"), "e2e")

    assert backend_state_root != str(typed), backend_state_root
    assert checked == (f"checked {backend_state_root}/browser-profile/e2e"
                       " for leftover browsers"), checked


def test_a_visible_window_left_on_purpose_is_not_reported_as_unchecked(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """close_orphans leaves a browser the person can see. That checked, and chose."""
    from host_access import browser_orphan

    sweep = _load_sweep()

    def leave_a_window(profile: str, owned: frozenset[int]) -> None:
        raise browser_orphan.BrowserProfileInUse(4321, headed=True)

    monkeypatch.setattr(sweep.browser_launch, "profile_root",
                        lambda: tmp_path / "state" / "browser-profile")
    monkeypatch.setattr(sweep, "close_orphans", leave_a_window)

    assert sweep.main(["stop-run-browsers", "e2e"]) == 0
    printed = capsys.readouterr().err
    assert "not checked" not in printed, printed
    assert _profile(tmp_path / "state") in printed, printed
    assert "visible browser window" in printed, printed


def test_the_sweep_hands_the_browser_owner_exactly_that_profile(tmp_path: Path, monkeypatch):
    """close_orphans is the discovery; it is asked for the e2e account's own profile."""
    sweep = _load_sweep()
    asked: list[tuple[str, frozenset[int]]] = []
    monkeypatch.setattr(sweep.browser_launch, "profile_root",
                        lambda: tmp_path / "state" / "browser-profile")
    monkeypatch.setattr(sweep, "close_orphans",
                        lambda profile, owned: asked.append((profile, owned)))

    assert sweep.main(["stop-run-browsers", "another-user"]) == 0
    assert asked == [(str(tmp_path / "state" / "browser-profile" / "another-user"), frozenset())]


def test_a_sweep_the_owner_refuses_reports_that_profile_once(tmp_path: Path, monkeypatch,
                                                             capsys):
    """No silent no-op: the refusal is one line naming the profile, and exit is non-zero."""
    sweep = _load_sweep()

    def refuse(profile: str, owned: frozenset[int]) -> None:
        raise RuntimeError("a browser still holds the profile")

    monkeypatch.setattr(sweep.browser_launch, "profile_root",
                        lambda: tmp_path / "state" / "browser-profile")
    monkeypatch.setattr(sweep, "close_orphans", refuse)

    assert sweep.main(["stop-run-browsers", "e2e"]) == 1
    err = capsys.readouterr().err
    assert err.count("were not checked") == 1, err
    assert _profile(tmp_path / "state") in err, err
    assert "RuntimeError" in err, err


def test_a_needed_read_the_sandbox_refuses_is_reported_as_not_checked(tmp_path: Path, monkeypatch, capsys):
    """The real sweep, not a stub: a lock it cannot interpret is never reported clean."""
    sweep = _load_sweep()
    profile = tmp_path / "state" / "browser-profile" / "e2e"
    profile.mkdir(parents=True)
    (profile / "SingletonLock").write_text("a regular file, not Chrome's symlink")
    monkeypatch.setattr(sweep.browser_launch, "profile_root", lambda: tmp_path / "state" / "browser-profile")

    assert sweep.main(["stop-run-browsers", "e2e"]) == 1
    err = capsys.readouterr().err
    assert err.count("were not checked") == 1, err
    assert "BrowserProfileInUse" in err, err


def test_a_profile_with_no_lock_is_clean(tmp_path: Path, monkeypatch, capsys):
    sweep = _load_sweep()
    (tmp_path / "state" / "browser-profile" / "e2e").mkdir(parents=True)
    monkeypatch.setattr(sweep.browser_launch, "profile_root", lambda: tmp_path / "state" / "browser-profile")

    assert sweep.main(["stop-run-browsers", "e2e"]) == 0
    assert "not checked" not in capsys.readouterr().err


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
