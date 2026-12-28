"""Interrupting the stop and service commands, run through the real scripts/corsia.

Every lifecycle function is the shipped one. The stand-ins are what lies outside
it: launchd, systemd, the server's HTTP end, and process listing.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from service_script_fixtures import fake_checkout


# One program behind every stand-in, sharing its state as files in one folder.
# The server is a real process, so a stop really signals it and waits for it.
_STAND_IN = r'''
import json, os, plistlib, signal, subprocess, sys, time
from pathlib import Path

root, name, args = Path(sys.argv[1]), sys.argv[2], sys.argv[3:]


def read(key):
    try:
        return (root / key).read_text()
    except FileNotFoundError:
        return ""


def server():
    pid = read("pid")
    try:
        os.kill(int(pid), 0)
    except (ValueError, ProcessLookupError):
        return ""
    return pid


def start_server():
    (root / "ready").unlink(missing_ok=True)
    child = subprocess.Popen(
        [sys.executable, "-IS", __file__, str(root), "server"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    (root / "pid").write_text(str(child.pid))
    while not (root / "ready").exists():
        time.sleep(0.01)


def finish_despite_ctrl_c():
    """Exit normally on Ctrl-C, as a program does that is already on its way out."""
    sys.stdout.flush()
    os.close(1)
    signal.signal(signal.SIGINT, lambda *_: os._exit(0))
    (root / "reached").touch()
    time.sleep(60)


def server_main():
    def stop(*_):
        if read("teardown") == "slow":
            (root / "reached").touch()
        else:
            os._exit(0)

    signal.signal(signal.SIGTERM, stop)
    (root / "ready").touch()
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        time.sleep(0.05)


def launchctl():
    generation = read("generation")
    if generation and read("leaving") and not server():
        generation = ""
    if args[0] == "print":
        if not generation:
            sys.exit(113)
        if server():
            print("\tpid = " + server())
        print("\tCORSIA_SERVICE_GENERATION => " + generation)
    elif args[0] == "bootstrap":
        if read("bootstrap") == "busy":
            (root / "bootstrap").unlink()
            sys.exit(5)
        plist = plistlib.loads(Path(args[2]).read_bytes())
        (root / "generation").write_text(plist["EnvironmentVariables"]["CORSIA_SERVICE_GENERATION"])
        (root / "leaving").unlink(missing_ok=True)
        start_server()
    elif args[0] == "bootout":
        if read("teardown") == "refused":
            sys.exit(5)
        if read("teardown") == "unconfirmed":
            (root / "generation").unlink()
            sys.exit(5)
        (root / "leaving").write_text("yes")
        os.kill(int(server()), signal.SIGTERM)


def systemctl():
    command = args[1]
    if command == "is-active":
        sys.exit(0 if server() and read("managed") else 3)
    elif command == "show":
        print({
            "MainPID": server() or "0",
            "FragmentPath": str(next((root / "home/.config/systemd/user").glob("*.service"))),
            "DropInPaths": "",
            "NeedDaemonReload": "no",
        }[args[4]])
    elif command == "start":
        start_server()
    elif command == "stop":
        os.kill(int(server()), signal.SIGTERM)
        while server():
            time.sleep(0.02)


def curl():
    method = args[args.index("-X") + 1] if "-X" in args else "GET"
    url = next(each for each in args if each.startswith("http://"))
    if not server():
        sys.exit(7)
    if url.endswith("/api/health"):
        return
    if url.endswith("/api/system/stop-local-model"):
        if read("local_model") == "fails":
            sys.exit(22)
        (root / "reached").touch()
        time.sleep(3)
    held = read("held")
    if "operation_id=" in url and method in read("unanswered").split():
        sys.exit(28)
    if method == "DELETE":
        if url.rpartition("operation_id=")[2] != held:
            print("409", end="")
            sys.exit(22)
        with (root / "releases").open("a") as releases:
            releases.write(held + "\n")
        (root / "held").unlink()
    elif method == "GET":
        if held and read("active") != "0" and not read("finishing"):
            (root / "reached").touch()
        print(json.dumps({
            "active": bool(held), "activeProcesses": int(read("active")),
            "operation_id": held or None, "status": "in_flight" if held else None,
        }))
        if held and read("finishing") == "status":
            finish_despite_ctrl_c()
    else:
        operation = json.loads(args[args.index("-d") + 1])["operation_id"]
        if "/ready?" not in url:
            for key in ("held", "operation"):
                (root / key).write_text(operation)
            if read("start") == "slow":
                (root / "reached").touch()
                time.sleep(3)
        print(json.dumps({"ok": True, "operation_id": operation}), end="\n200")
        if read("finishing") == "start":
            finish_despite_ctrl_c()


def plutil():
    plist = plistlib.loads(Path(args[-1]).read_bytes())
    if args[0] == "-extract":
        for key in args[1].split("."):
            plist = plist[int(key) if key.isdigit() else key]
        print(plist)


def lsof():
    if not server():
        sys.exit(1)
    print("n" + read("backend") if "cwd" in args else server())


def ps():
    print("python -m uvicorn main:app")


def date():
    # A fixed time, so a clock change on this machine can't end the drain wait early.
    print(1_800_000_000 if args == ["+%s"] else time.strftime(args[-1][1:], time.gmtime(1_800_000_000)))
    if read("held") and read("finishing") == "date":
        finish_despite_ctrl_c()


def sleep():
    if read("finishing") == "sleep":
        finish_despite_ctrl_c()
    time.sleep(0.2)


def uname():
    print(read("platform"))


{"launchctl": launchctl, "systemctl": systemctl, "curl": curl, "plutil": plutil, "lsof": lsof,
 "ps": ps, "uname": uname, "date": date, "sleep": sleep,
 "server": server_main, "start-server": start_server}[name]()
'''
_STAND_INS = ("launchctl", "systemctl", "curl", "plutil", "lsof", "ps", "uname", "date", "sleep")


class _Install:
    """A disposable checkout with a running server and the commands to manage it."""

    def __init__(self, tmp_path: Path, platform: str) -> None:
        self.root = tmp_path / "outside"
        binaries = self.root / "bin"
        binaries.mkdir(parents=True)
        (self.root / "home").mkdir()
        self.checkout = fake_checkout(tmp_path / "checkout")
        self.program = self.root / "stand_in.py"
        self.program.write_text(_STAND_IN)
        for name in _STAND_INS:
            executable = binaries / name
            executable.write_text(
                f'#!/bin/sh\nexec "{sys.executable}" -IS "{self.program}" "{self.root}" {name} "$@"\n'
            )
            executable.chmod(0o755)
        self.put("platform", platform)
        self.put("backend", str(self.checkout / "backend"))
        self.put("active", "0")
        env_file = tmp_path / "service.env"
        env_file.touch()
        self.env = {
            "HOME": str(self.root / "home"),
            "PATH": f"{binaries}:/usr/bin:/bin:/usr/sbin:/sbin",
            "BACKEND_PORT": "45993",
            "BACKEND_LOG": str(tmp_path / "backend.log"),
            "LAUNCH_AGENTS_DIR": str(tmp_path / "agents"),
            "CORSIA_ENV_FILE": str(env_file),
            "CORSIA_WORKSPACE": str(tmp_path / "workspace"),
            "CORSIA_STATE_DIR": str(tmp_path / "state"),
            "CORSIA_RESTART_CALLER_TOKEN": "disposable",
        }

    def put(self, key: str, value: str) -> None:
        (self.root / key).write_text(value)

    def lines(self, key: str) -> list[str]:
        path = self.root / key
        return path.read_text().splitlines() if path.exists() else []

    def server_runs(self) -> bool:
        try:
            os.kill(int(self.lines("pid")[0]), 0)
        except ProcessLookupError:
            return False
        return True

    def start(self, *, managed: bool) -> None:
        begin = ["start-server"]
        if managed:
            status, output = self.run("service", "install")
            assert status == 0, output
            self.put("managed", "yes")
            plist = Path(self.env["LAUNCH_AGENTS_DIR"]) / "com.corsia.prod.plist"
            begin = ["launchctl", "bootstrap", "gui", str(plist)]
            if self.lines("platform") == ["Linux"]:
                begin = ["systemctl", "--user", "start"]
        subprocess.run(
            [sys.executable, "-IS", str(self.program), str(self.root), *begin], check=True, timeout=30
        )
        assert self.server_runs()

    def spawn(self, *command: str) -> subprocess.Popen[bytes]:
        # A file, not a pipe: a child that outlives an interrupted shell keeps a pipe open.
        with (self.root / "output").open("wb") as output:
            return subprocess.Popen(
                ["/bin/bash", str(self.checkout / "scripts" / "corsia"), *command],
                env=self.env, stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
            )

    def run(self, *command: str) -> tuple[int, str]:
        status = self.spawn(*command).wait(timeout=60)
        return status, (self.root / "output").read_text()

    def interrupt(self, signum: int, *command: str) -> str:
        """Signal the command at the marked point; it must die of it. Return its output."""
        status, output = self.signal_at_mark(signum, *command)
        assert status in {-signum, 128 + signum}, output
        return output

    def signal_at_mark(self, signum: int, *command: str) -> tuple[int, str]:
        """Signal the command once it reaches the marked point; return how it ended."""
        process = self.spawn(*command)
        try:
            deadline = time.monotonic() + 30
            while not (self.root / "reached").exists():
                assert process.poll() is None, (self.root / "output").read_text()
                assert time.monotonic() < deadline, "the command never reached the wait"
                time.sleep(0.02)
            # A terminal signals the whole process group; kill signals one process.
            if signum == signal.SIGTERM:
                process.send_signal(signum)
            else:
                os.killpg(process.pid, signum)
            status = process.wait(timeout=30)
        finally:
            # A helper outlives a shell that was signalled alone. Left running, it
            # would poll past this test's stand-ins into the real service manager.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
        return status, (self.root / "output").read_text()


@pytest.fixture
def install(tmp_path: Path):
    created: list[_Install] = []

    def create(platform: str, *, managed: bool) -> _Install:
        created.append(_Install(tmp_path, platform))
        created[0].start(managed=managed)
        return created[0]

    yield create
    for each in created:
        if each.lines("pid") and each.server_runs():
            os.kill(int(each.lines("pid")[0]), signal.SIGKILL)


_STOP = ("stop",)
_SERVICE_STOP = ("service", "stop")
_SERVICE_RESTART = ("service", "restart")
_LAUNCHD_STOP = pytest.param("Darwin", True, _STOP, id="launchd-stop")
_LAUNCHD_SERVICE_STOP = pytest.param("Darwin", True, _SERVICE_STOP, id="launchd-service-stop")
_LAUNCHD_RESTART = pytest.param("Darwin", True, _SERVICE_RESTART, id="launchd-service-restart")
_DIRECT_STOP = pytest.param("Darwin", False, _STOP, id="direct-stop")
_SYSTEMD_STOP = pytest.param("Linux", True, _SERVICE_STOP, id="systemd-service-stop")
_SYSTEMD_RESTART = pytest.param("Linux", True, _SERVICE_RESTART, id="systemd-service-restart")
_COMMAND = ("platform", "managed", "command")
_SIGNALS = pytest.mark.parametrize(
    "signum",
    [signal.SIGINT, signal.SIGTERM, signal.SIGHUP],
    ids=["ctrl-c", "terminate", "terminal-closed"],
)


def _assert_drain_interrupted(service: _Install, signum: int, command: tuple[str, ...]) -> None:
    service.put("active", "1")

    output = service.interrupt(signum, *command)

    assert service.lines("releases") == service.lines("operation"), output
    assert len(service.lines("releases")) == 1
    assert service.server_runs()


@_SIGNALS
@pytest.mark.parametrize(
    _COMMAND, [_LAUNCHD_STOP, _LAUNCHD_SERVICE_STOP, _LAUNCHD_RESTART, _DIRECT_STOP]
)
def test_signal_during_the_drain_releases_the_exact_hold_once(
    install, platform: str, managed: bool, command: tuple[str, ...], signum: int
) -> None:
    _assert_drain_interrupted(install(platform, managed=managed), signum, command)


@pytest.mark.parametrize(
    _COMMAND,
    [
        pytest.param("Linux", True, _STOP, id="systemd-stop"),
        _SYSTEMD_STOP,
        _SYSTEMD_RESTART,
        pytest.param("Linux", True, ("service", "uninstall"), id="systemd-service-uninstall"),
        pytest.param("Linux", False, ("stop", "--stop-local-model"), id="linux-direct-stop"),
    ],
)
@_SIGNALS
def test_signal_during_a_linux_drain_releases_the_exact_hold_once(
    install, platform: str, managed: bool, command: tuple[str, ...], signum: int
) -> None:
    _assert_drain_interrupted(install(platform, managed=managed), signum, command)


@_SIGNALS
@pytest.mark.parametrize(
    _COMMAND, [_LAUNCHD_STOP, _LAUNCHD_RESTART, _DIRECT_STOP, _SYSTEMD_STOP, _SYSTEMD_RESTART]
)
def test_signal_before_the_server_answers_the_start_releases_the_hold(
    install, platform: str, managed: bool, command: tuple[str, ...], signum: int
) -> None:
    """The server takes the hold before it replies, so the command cannot learn the id from the reply."""
    service = install(platform, managed=managed)
    service.put("start", "slow")

    output = service.interrupt(signum, *command)

    assert service.lines("releases") == service.lines("operation") != [], output
    assert service.server_runs()


@pytest.mark.parametrize("finishing", ["start", "date", "status", "sleep"])
@pytest.mark.parametrize(
    _COMMAND, [_LAUNCHD_STOP, _LAUNCHD_RESTART, _DIRECT_STOP, _SYSTEMD_STOP, _SYSTEMD_RESTART]
)
def test_ctrl_c_is_not_lost_when_the_running_helper_finishes_normally(
    install, platform: str, managed: bool, command: tuple[str, ...], finishing: str
) -> None:
    """Bash drops a Ctrl-C when the child it is waiting for exits instead of dying of it."""
    service = install(platform, managed=managed)
    service.put("finishing", finishing)
    _assert_drain_interrupted(service, signal.SIGINT, command)


@pytest.mark.parametrize("helper", ["start", "clock", "status"])
def test_ctrl_c_is_not_lost_after_a_helper_has_written_its_output(tmp_path: Path, helper: str) -> None:
    """Bash has read all of a $(...) and waits for its shell to exit: it drops the signal, handler or not."""
    script = tmp_path / "command.sh"
    script.write_text(f"""
source scripts/corsia.d/runtime.sh
PYTHON={sys.executable}
CORSIA_DRAIN_MAX_WAIT=60
current_drain_url() {{ echo 'http://server/drain?x=1'; }}
cancel_failed_drain() {{ echo released; }}
warn() {{ echo "went on: $1"; }}
answer() {{ echo "$2"; [ "$1" = {helper} ] || return 0; exec 1>&-; sleep 0.3; kill -INT $$; exit 0; }}
loopback_curl() {{ case "$*" in *POST*) answer start x ;; *) answer status x ;; esac; }}
runtime_epoch_seconds() {{ answer clock 1800000000; }}
[ {helper} = start ] || CORSIA_RESTART_OPERATION_ID=held
run_owned_restart_lifecycle drain_and_wait
""")
    ended = subprocess.run(
        ["/bin/bash", str(script)], cwd=Path(__file__).parents[2],
        capture_output=True, text=True, timeout=30, start_new_session=True,
    )

    assert ended.returncode in {-signal.SIGINT, 128 + signal.SIGINT}, ended
    assert "went on" not in ended.stdout and ended.stdout.endswith("released\n"), ended


@pytest.mark.parametrize("name", ["HUP", "INT"])
def test_signal_while_bash_reads_a_substitution_ends_the_command(tmp_path: Path, name: str) -> None:
    """Bash 5.2 then reads the handler as part of the $(...); it used to refuse it and go on."""
    # A file, not `-c`: macOS's Bash 3.2 can skip the EXIT clean-up of `-c` text.
    script = tmp_path / "command.sh"
    script.write_text(f"""
source scripts/corsia.d/runtime.sh
current_drain_url() {{ :; }}
cancel_failed_drain() {{ echo "released $2"; }}
# The first $(...) leaves the signal waiting for Bash to start reading the second.
_wait_for_drain() {{ local both="$(kill -{name} $$)$(echo)"; echo "went on"; }}
CORSIA_RESTART_OPERATION_ID=held
run_owned_restart_lifecycle drain_and_wait
""")
    ended = subprocess.run(
        ["/bin/bash", str(script)], cwd=Path(__file__).parents[2],
        capture_output=True, text=True, timeout=30, start_new_session=True,
    )

    signum = signal.Signals[f"SIG{name}"]
    assert ended.returncode in {-signum, 128 + signum}, ended
    assert (ended.stdout, ended.stderr) == ("released held\n", "")


@_SIGNALS
def test_interrupted_command_releases_the_hold_when_status_cannot_be_read(install, signum: int) -> None:
    service = install("Darwin", managed=True)
    service.put("active", "1")
    service.put("unanswered", "GET")

    output = service.interrupt(signum, "stop")

    assert service.lines("releases") == service.lines("operation") != [], output


@_SIGNALS
def test_interrupted_command_says_when_the_hold_could_not_be_released(install, signum: int) -> None:
    service = install("Darwin", managed=True)
    service.put("active", "1")
    service.put("unanswered", "GET DELETE")

    output = service.interrupt(signum, "stop")

    assert service.lines("held") == service.lines("operation") != [], output
    assert "Could not cancel drain mode" in output


@_SIGNALS
@pytest.mark.parametrize(_COMMAND, [_LAUNCHD_STOP, _DIRECT_STOP, _SYSTEMD_STOP])
def test_signal_after_a_stop_began_teardown_keeps_the_hold(
    install, platform: str, managed: bool, command: tuple[str, ...], signum: int
) -> None:
    service = install(platform, managed=managed)
    service.put("teardown", "slow")

    output = service.interrupt(signum, *command)

    assert service.lines("held") == service.lines("operation") != [], output
    assert service.lines("releases") == []


def test_ctrl_c_after_the_old_server_stopped_still_starts_the_new_one(install) -> None:
    """The drain wait's Ctrl-C handler must end with the wait: ending here would leave no server."""
    service = install("Darwin", managed=True)
    before = service.lines("pid")
    service.put("bootstrap", "busy")
    service.put("finishing", "sleep")

    status, output = service.signal_at_mark(signal.SIGINT, *_SERVICE_RESTART)

    assert "retrying bootstrap" in output
    assert status == 0, output
    assert service.server_runs()
    assert service.lines("pid") != before


@pytest.mark.parametrize(
    _COMMAND, [_LAUNCHD_STOP, _LAUNCHD_RESTART, _DIRECT_STOP, _SYSTEMD_STOP, _SYSTEMD_RESTART]
)
def test_completed_command_sends_no_release(
    install, platform: str, managed: bool, command: tuple[str, ...]
) -> None:
    service = install(platform, managed=managed)
    before = service.lines("pid")

    status, output = service.run(*command)

    assert status == 0, output
    assert len(service.lines("operation")) == 1, output
    assert service.lines("releases") == []
    assert service.server_runs() == (command == _SERVICE_RESTART)
    assert (service.lines("pid") != before) == (command == _SERVICE_RESTART)


@pytest.mark.parametrize("teardown", ["refused", "unconfirmed"])
def test_failed_stop_releases_its_hold_once(install, teardown: str) -> None:
    """No restart follows a stop, so the stop itself settles its operation."""
    service = install("Darwin", managed=True)
    service.put("teardown", teardown)

    status, output = service.run("stop")

    assert status == 1, output
    assert "stop failed (bounded bootout exit" in output
    assert service.lines("releases") == service.lines("operation") != []


def test_failed_local_model_stop_releases_the_hold_once_and_keeps_the_service(install) -> None:
    service = install("Darwin", managed=True)
    service.put("local_model", "fails")

    status, output = service.run("stop", "--stop-local-model")

    assert status == 1, output
    assert "Could not stop the local model" in output
    assert service.lines("releases") == service.lines("operation") != []
    assert service.server_runs()


@_SIGNALS
def test_signal_during_the_local_model_stop_releases_the_hold(install, signum: int) -> None:
    """The service is still up at this step, so teardown has not begun."""
    service = install("Darwin", managed=True)

    output = service.interrupt(signum, "stop", "--stop-local-model")

    assert service.lines("releases") == service.lines("operation") != [], output
    assert service.server_runs()
