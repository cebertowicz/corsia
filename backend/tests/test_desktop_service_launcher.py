"""The bundled backend launcher tells the backend its port and workspace."""

from __future__ import annotations

import json
import re
import shutil
import shlex
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest


BACKEND = Path(__file__).resolve().parents[1]
LAUNCHER = BACKEND.parent / "desktop" / "scripts" / "corsia-service"


def _bundle_with_recording_python(contents: Path) -> Path:
    resources = contents / "Resources"
    (resources / "bin").mkdir(parents=True)
    (resources / "python314t" / "bin").mkdir(parents=True)
    (resources / "python314t" / "libexec").mkdir(parents=True)
    # The launcher asks the bundled backend for its state root, so the fake
    # bundle carries the real resolver, in app-bundle position.
    infra = resources / "backend" / "infra"
    infra.mkdir(parents=True)
    (infra / "__init__.py").write_text("")
    for module in ("platform_paths.py", "service_file.py", "fs_durability.py", "log_files.py"):
        shutil.copy(BACKEND / "infra" / module, infra / module)
    (contents / "Info.plist").write_text(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
        "<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n"
        "<plist version=\"1.0\"><dict>"
        "<key>CFBundleShortVersionString</key><string>1.2.3</string>"
        "<key>CFBundleVersion</key><string>456</string>"
        "</dict></plist>\n"
    )
    launchctl = resources / "bin" / "launchctl"
    launchctl.write_text("#!/bin/sh\nexit 0\n")
    launchctl.chmod(0o755)
    launcher = resources / "bin" / "corsia-service"
    shutil.copy(LAUNCHER, launcher)
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR)
    # The server starts through the named interpreter; python3 only runs the
    # launcher's helper reads, so it refuses a uvicorn start.
    python3 = resources / "python314t" / "bin" / "python3"
    python3.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *uvicorn*) echo "server started through python3, not CORSIA" >&2; exit 97 ;;\n'
        f'  *) exec "{sys.executable}" "$@" ;;\n'
        "esac\n"
    )
    python3.chmod(python3.stat().st_mode | stat.S_IXUSR)
    interpreter = resources / "python314t" / "libexec" / "CORSIA"
    # Only the service start is faked. Anything else runs on a real interpreter.
    interpreter.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        "  *uvicorn*)\n"
        '    printf "BACKEND_PORT=%s\\n" "${BACKEND_PORT-unset}"\n'
        '    printf "CORSIA_WORKSPACE=%s\\n" "${CORSIA_WORKSPACE-unset}"\n'
        '    printf "CORSIA_SERVICE_GENERATION=%s\\n" "${CORSIA_SERVICE_GENERATION-unset}"\n'
        '    printf "CORSIA_STATE_DIR=%s\\n" "${CORSIA_STATE_DIR-unset}"\n'
        '    printf "CORSIA_DESKTOP_BUNDLE=%s\\n" "${CORSIA_DESKTOP_BUNDLE-unset}"\n'
        '    printf "PYTHON_GIL=%s\\n" "${PYTHON_GIL-unset}"\n'
        '    printf "CORSIA_ONNX_PYTHON=%s\\n" "${CORSIA_ONNX_PYTHON-unset}"\n'
        '    printf "PATH=%s\\n" "$PATH"\n'
        '    printf "GIT_CONFIG_NOSYSTEM=%s\\n" "${GIT_CONFIG_NOSYSTEM-unset}"\n'
        '    printf "GIT_TERMINAL_PROMPT=%s\\n" "${GIT_TERMINAL_PROMPT-unset}"\n'
        '    printf "ARGS=%s\\n" "$*" ;;\n'
        f'  *) exec "{sys.executable}" "$@" ;;\n'
        "esac\n"
    )
    interpreter.chmod(interpreter.stat().st_mode | stat.S_IXUSR)
    return launcher


def _home(state: Path) -> Path:
    """Each test state root gets its own HOME, so its app folder is its own."""
    return state.with_name(f"{state.name}-home")


def _app_dir(state: Path) -> Path:
    return _home(state) / "Library" / "Application Support" / "CORSIA"


def _launch(
    launcher: Path,
    state: Path,
    *arguments: str,
    env: dict[str, str] | None = None,
    home: Path | None = None,
    state_override: bool = True,
) -> str:
    subprocess.run(
        [str(launcher), *arguments],
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(home or _home(state)),
            **({"CORSIA_STATE_DIR": str(state)} if state_override else {}),
            "CORSIA_TEST_LAUNCHCTL": str(launcher.parent / "launchctl"),
            **(env or {}),
        },
        check=True,
        timeout=30,
    )
    from infra.log_files import logs_dir

    return (logs_dir(state, home=home or _home(state)) / "service.log").read_text()


def _startup_line(log: str) -> str:
    return next(line for line in log.splitlines() if line.startswith("CORSIA bundled backend startup: "))


def _service_file(state: Path, content: str | dict) -> None:
    """Write service.json where the app shell does: the app folder, not state."""
    app_dir = _app_dir(state)
    app_dir.mkdir(parents=True, exist_ok=True)
    text = content if isinstance(content, str) else json.dumps(content)
    (app_dir / "service.json").write_text(text)


def test_launcher_defaults_state_to_the_app_folder_child_and_exports_no_override(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    app_dir = _app_dir(state)
    _service_file(state, {"workspace": "/w", "port": 18788})

    log = _launch(launcher, app_dir / "state", home=_home(state), state_override=False)

    assert f"state_dir={app_dir / 'state'} " in log
    assert "CORSIA_WORKSPACE=/w" in log
    # The backend derives the same root itself; the rule lives in one place.
    assert "CORSIA_STATE_DIR=unset" in log
    assert "CORSIA_DESKTOP_BUNDLE=unset" in log


def test_launcher_selects_free_threaded_backend_and_classifier_helper(tmp_path):
    contents = tmp_path / "CORSIA.app" / "Contents"
    launcher = _bundle_with_recording_python(contents)
    log = _launch(launcher, tmp_path / "state", env={"PYTHON_GIL": "1"})

    assert "PYTHON_GIL=unset" in log.splitlines()
    assert any(line.startswith("ARGS=-X gil=0 -m uvicorn ") for line in log.splitlines())
    assert f"CORSIA_ONNX_PYTHON={contents / 'Resources/python/bin/python3'}" in log.splitlines()


def test_launcher_moves_a_preview_flat_folder_into_state_before_starting(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    app_dir = _app_dir(state)
    _service_file(state, {"workspace": "/w", "port": 18788})
    (app_dir / "corsia.db").write_text("preview database")
    (app_dir / "logs").mkdir()
    (app_dir / "logs" / "service.log").write_text("preview log\n")

    log = _launch(launcher, app_dir / "state", home=_home(state), state_override=False)

    assert (app_dir / "state" / "corsia.db").read_text() == "preview database"
    assert not (app_dir / "corsia.db").exists()
    assert not (app_dir / "logs").exists()
    # The existing preview migration retains the old log; on macOS new output
    # goes to the new log folder instead of appending to that historical file.
    old_log = (app_dir / "state" / "logs" / "service.log").read_text()
    if sys.platform == "darwin":
        assert old_log == "preview log\n"
        assert not log.startswith("preview log\n")
    else:
        assert old_log.startswith("preview log\n")
    assert (app_dir / "service.json").is_file()


def test_launcher_replaces_service_log_symlink(tmp_path):
    from infra.log_files import logs_dir

    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    path = logs_dir(state, home=_home(state)) / "service.log"
    path.parent.mkdir(parents=True)
    target = tmp_path / "target"
    target.write_text("untouched")
    path.symlink_to(target)
    _launch(launcher, state, "--port", "18788")
    assert target.read_text() == "untouched"
    assert path.is_file() and not path.is_symlink()


def test_launcher_starts_without_arguments_on_loopback_and_uses_bundle_generation(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path)
    state = tmp_path / "state"
    _service_file(state, {"workspace": "/Users/someone/corsia", "port": 18788})

    log = _launch(launcher, state)

    assert "BACKEND_PORT=18788" in log
    assert "CORSIA_SERVICE_GENERATION=1.2.3+456" in log
    assert "--host 127.0.0.1 --port 18788" in log


def test_launcher_exports_the_port_it_serves_on(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path)

    log = _launch(launcher, tmp_path / "state", "--host", "127.0.0.1", "--port", "18788")

    assert "BACKEND_PORT=18788" in log


def test_launcher_prefers_its_bundled_git_and_disables_system_config(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path)
    resources = launcher.parent.parent
    git_core = resources / "libexec" / "git-core"
    git_core.mkdir(parents=True)
    (git_core / "git").write_text("#!/bin/sh\n")
    (git_core / "git").chmod(0o755)
    # The person's login PATH reaches the system Git first.
    (resources / "backend").mkdir(exist_ok=True)
    (resources / "backend" / "cli_location.py").write_text(
        "def login_shell_path():\n    return '/usr/bin:/opt/homebrew/bin'\n"
    )

    log = _launch(launcher, tmp_path / "state", "--port", "18788")

    assert (
        f"PATH={git_core}:/usr/bin:/opt/homebrew/bin:{resources / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin\n"
        in log
    )
    assert f"CORSIA bundled backend: git={git_core / 'git'}\n" in log
    assert "GIT_CONFIG_NOSYSTEM=1" in log
    assert "GIT_TERMINAL_PROMPT=0" in log


def test_launcher_exports_the_port_given_as_one_argument(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path)

    log = _launch(launcher, tmp_path / "state", "--port=18789")

    assert "BACKEND_PORT=18789" in log


def test_launcher_leaves_backend_port_unset_without_a_port(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path)

    log = _launch(launcher, tmp_path / "state", "--host", "127.0.0.1")

    assert "BACKEND_PORT=unset" in log


def test_launcher_exports_the_workspace_from_service_json(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path)
    state = tmp_path / "state"
    _service_file(state, {"workspace": "/Users/someone/corsia", "port": 47895})

    log = _launch(launcher, state, "--host", "127.0.0.1")

    assert "CORSIA_WORKSPACE=/Users/someone/corsia" in log
    assert _startup_line(log).endswith(
        "port=47895 workspace=/Users/someone/corsia generation=1.2.3+456"
    )
    assert "BACKEND_PORT=47895" in log
    assert "--port 47895" in log


def test_launcher_prefers_the_explicit_port_and_workspace_over_service_json(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path)
    state = tmp_path / "state"
    _service_file(state, {"workspace": "/from/file", "port": 47895})

    log = _launch(
        launcher,
        state,
        "--port",
        "18788",
        env={"CORSIA_WORKSPACE": "/from/environment"},
    )

    assert "CORSIA_WORKSPACE=/from/environment" in log
    assert "BACKEND_PORT=18788" in log
    assert "47895" not in log


def test_launcher_without_service_json_leaves_the_workspace_to_the_backend(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path)

    log = _launch(launcher, tmp_path / "state", "--port", "18788")

    assert "CORSIA_WORKSPACE=unset" in log
    assert _startup_line(log).endswith("workspace=unset generation=1.2.3+456")


def test_launcher_parses_service_json_and_never_executes_it(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path)
    marker = tmp_path / "ran"
    # Valid JSON whose value and key name are shell syntax, then a file that
    # is a shell script outright: neither may run.
    first_state = tmp_path / "first"
    value = f"/w/$(touch {marker})`touch {marker}`"
    _service_file(
        first_state,
        {"workspace": value, f"$(touch {marker})": "x", "port": 18790},
    )
    second_state = tmp_path / "second"
    _service_file(second_state, f"workspace=/w; touch {marker}\n")

    first = _launch(launcher, first_state, "--host", "127.0.0.1")
    second = _launch(launcher, second_state, "--host", "127.0.0.1")

    assert not marker.exists()
    assert f"CORSIA_WORKSPACE={value}" in first
    assert "service.json unreadable" in second
    assert "CORSIA_WORKSPACE=unset" in second


def test_launcher_ignores_and_logs_unknown_keys_without_their_values(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path)
    state = tmp_path / "state"
    _service_file(
        state,
        {
            "workspace": "/w",
            "CORSIA_STATE_DIR": "/elsewhere",
            "ANTHROPIC_API_KEY": "sk-secret-value",
            "PATH": "/evil",
        },
    )

    log = _launch(launcher, state, "--port", "18788")

    for key in ("CORSIA_STATE_DIR", "ANTHROPIC_API_KEY", "PATH"):
        assert f"ignoring unsupported key {key}" in log
    assert "sk-secret-value" not in log
    assert "/evil" not in log and "/elsewhere" not in log
    assert f"state_dir={state} " in log
    assert "CORSIA_WORKSPACE=/w" in log


def test_launcher_allows_a_service_from_its_own_bundle(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path)
    own_launchctl = tmp_path / "own-launchctl"
    own_launchctl.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  list) printf 'PID\\tStatus\\tLabel\\n123\\t0\\tai.corsia.service\\n' ;;\n"
        f"  print) printf 'ai.corsia.service = {{\\n\\tprogram = {launcher}\\n}}\\n' ;;\n"
        "esac\n"
    )
    own_launchctl.chmod(0o755)

    log = _launch(
        launcher,
        tmp_path / "state",
        "--port",
        "18788",
        env={"CORSIA_TEST_LAUNCHCTL": str(own_launchctl)},
    )

    assert "BACKEND_PORT=18788" in log


def test_launcher_refuses_a_foreign_corsia_job_without_respawning(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path)
    foreign_launchctl = tmp_path / "foreign-launchctl"
    foreign_launchctl.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  list) printf 'PID\\tStatus\\tLabel\\n-\\t0\\tcom.corsia.prod\\n' ;;\n"
        "  print) printf 'com.corsia.prod = {\\n\\tpath = /opt/corsia/bin/corsia\\n}\\n' ;;\n"
        "esac\n"
    )
    foreign_launchctl.chmod(0o755)

    log = _launch(
        launcher,
        tmp_path / "state",
        "--port",
        "18788",
        env={"CORSIA_TEST_LAUNCHCTL": str(foreign_launchctl)},
    )

    assert "foreign CORSIA service com.corsia.prod owns this Mac" in log
    assert "BACKEND_PORT=" not in log


def test_launcher_refuses_when_corsia_service_inspection_fails(tmp_path):
    for failure in ("list", "print"):
        launcher = _bundle_with_recording_python(tmp_path / failure)
        failing_launchctl = tmp_path / f"{failure}-launchctl"
        failing_launchctl.write_text(
            "#!/bin/sh\n"
            'case "$1" in\n'
            f"  list) [ '{failure}' = list ] && exit 1; printf 'PID\\tStatus\\tLabel\\n-\\t0\\tcom.corsia.prod\\n' ;;\n"
            "  print) exit 1 ;;\n"
            "esac\n"
        )
        failing_launchctl.chmod(0o755)

        log = _launch(
            launcher,
            tmp_path / f"{failure}-state",
            "--port",
            "18788",
            env={"CORSIA_TEST_LAUNCHCTL": str(failing_launchctl)},
        )

        assert "could not inspect CORSIA service" in log
        assert "BACKEND_PORT=" not in log


OWNERSHIP_FIXTURES = json.loads(
    (LAUNCHER.parents[1] / "tests/fixtures/launchctl-ownership.json").read_text()
)


@pytest.mark.parametrize(
    "fixture,self_identity",
    [(case, False) for case in OWNERSHIP_FIXTURES]
    + [(next(case for case in OWNERSHIP_FIXTURES if case["name"] == "private_environment"), True)],
    ids=[case["name"] for case in OWNERSHIP_FIXTURES] + ["private_environment_self"],
)
def test_launcher_shared_ownership_fixtures(tmp_path, fixture, self_identity):
    bundle = tmp_path / "CORSIA With Spaces.app"
    launcher = _bundle_with_recording_python(bundle / "Contents")
    details = fixture["details"].replace("@BUNDLE@", str(bundle))
    fake = tmp_path / "fixture-launchctl"
    fake.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  list) printf '123 0 ai.corsia.service\\n' ;;\n"
        f"  print) printf '%s' {shlex.quote(details)} ;;\n"
        "esac\n"
    )
    fake.chmod(0o755)
    env = {"CORSIA_TEST_LAUNCHCTL": str(fake)}
    if self_identity or fixture.get("xpc_service_name"):
        env["XPC_SERVICE_NAME"] = fixture.get("xpc_service_name", "ai.corsia.service")
    log = _launch(launcher, tmp_path / "state", env=env)
    assert ("ARGS=" in log) is fixture["owned"]
    assert "launchctl print ai.corsia.service" in log
    for sensitive in fixture.get("sensitive_values", []):
        assert sensitive not in log
    for ignored in fixture.get("ignored_metadata", []):
        assert ignored.replace("@BUNDLE@", str(bundle)) not in log
    assert "SECRET" not in log
    assert "EnvironmentVariables" not in log
    if fixture["name"] == "private_environment":
        assert "program = /foreign/service" in log
        assert "state = running" in log
        assert "pid = 123" in log
    expected_identity = "ai.corsia.service" if self_identity or fixture.get("xpc_service_name") else "unset"
    assert f"XPC_SERVICE_NAME={expected_identity}" in log
    if not fixture["owned"]:
        assert "refused to start:" in log


@pytest.mark.parametrize("owned", [True, False])
def test_launcher_logs_the_top_level_spawn_type_without_changing_ownership(tmp_path, owned):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app/Contents")
    program = str(launcher) if owned else "/foreign/service"
    job = (
        "ai.corsia.service = {\n"
        f" program = {program}\n"
        " spawn type = interactive (4)\n"
        " event triggers => {\n"
        "  spawn type = nested (0)\n"
        " }\n"
        "}\n"
    )
    fake = tmp_path / "spawn-type-launchctl"
    fake.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        " list) printf '123 0 ai.corsia.service\\n' ;;\n"
        f" print) printf '%s' {shlex.quote(job)} ;;\n"
        "esac\n"
    )
    fake.chmod(0o755)
    log = _launch(launcher, tmp_path / "state", env={"CORSIA_TEST_LAUNCHCTL": str(fake)})
    assert "spawn type = interactive (4)" in log.splitlines()
    assert "spawn type = nested" not in log
    assert ("ARGS=" in log) is owned
    assert ("refused to start:" in log) is not owned


@pytest.mark.parametrize("details", ["state = first registration", "program = /foreign/service"])
def test_launcher_parses_inherited_xpc_when_parent_is_not_launchd(tmp_path, details):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app/Contents")
    job = f"ai.corsia.service = {{\n {details}\n}}\n"
    fake = tmp_path / "self-launchctl"
    fake.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        " list) printf '123 0 ai.corsia.service\\n' ;;\n"
        f" print) printf '%s\\n' {shlex.quote(job)} ;;\n"
        "esac\n"
    )
    fake.chmod(0o755)
    log = _launch(launcher, tmp_path / "state", env={
        "CORSIA_TEST_LAUNCHCTL": str(fake), "XPC_SERVICE_NAME": "ai.corsia.service",
    })
    assert "ARGS=" not in log
    assert "XPC_SERVICE_NAME=ai.corsia.service" in log
    assert details in log
    assert "refused to start:" in log


def test_launcher_self_identity_does_not_exempt_other_corsia_jobs(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app/Contents")
    fake = tmp_path / "mixed-launchctl"
    fake.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        " list) printf '123 0 ai.corsia.service\\n456 0 com.corsia.prod\\n' ;;\n"
        ' print) case "$2" in\n'
        f"  */ai.corsia.service) printf 'ai.corsia.service = {{\\n program = %s\\n}}\\n' {shlex.quote(str(launcher))} ;;\n"
        "  *) printf 'com.corsia.prod = {\\n program = /foreign/service\\n}\\n' ;;\n"
        " esac ;;\n"
        "esac\n"
    )
    fake.chmod(0o755)
    log = _launch(launcher, tmp_path / "state", env={
        "CORSIA_TEST_LAUNCHCTL": str(fake), "XPC_SERVICE_NAME": "ai.corsia.service",
    })
    assert "foreign CORSIA service com.corsia.prod" in log
    assert "ARGS=" not in log


def test_launcher_self_predicate_requires_launchd_parent():
    helper = re.search(r"is_launchd_self\(\) \{\n.*?\n\}", LAUNCHER.read_text(), re.DOTALL).group()
    cases = [("ai.corsia.service", 1, True), ("com.corsia.prod", 1, False)]
    cases += [
        ("ai.corsia.service", case["parent_pid"], case["is_self"])
        for case in OWNERSHIP_FIXTURES if "is_self" in case
    ]
    for label, parent_pid, expected in cases:
        result = subprocess.run(
            ["/bin/sh", "-c", helper + '\nis_launchd_self "$1" "$2"', "test", label, str(parent_pid)],
            env={"XPC_SERVICE_NAME": "ai.corsia.service"},
            check=False,
            timeout=5,
        )
        assert (result.returncode == 0) is expected


@pytest.mark.parametrize(
    "content",
    [
        {"state_dir": "relative/state", "port": 18788},
        {"state_dir": 3},
        "{not json",
        '{"state_dir": "/adopted/bad\\u0007name"}',
    ],
)
def test_launcher_refuses_a_damaged_service_json_instead_of_opening_the_default_state(tmp_path, content):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    app_dir = _app_dir(state)
    _service_file(state, content)

    result = subprocess.run(
        [str(launcher)],
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(_home(state)),
            "CORSIA_TEST_LAUNCHCTL": str(launcher.parent / "launchctl"),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )

    # It stops (exit 0, so launchd does not respawn it) and never creates or opens the default root.
    assert result.returncode == 0
    assert "refused to start" in result.stderr and "no other state folder was opened" in result.stderr
    assert "CORSIA_STATE_DIR" not in result.stdout and "state_dir=" not in result.stdout
    assert not (app_dir / "state").exists()


def _crash_first_service_file_import(launcher: Path) -> None:
    module = launcher.parent.parent / "backend" / "infra" / "service_file.py"
    marker = module.parent / "first-import-failed"
    text = module.read_text()
    text = text.replace(
        "from __future__ import annotations\n",
        "from __future__ import annotations\n"
        "from pathlib import Path as _TestPath\n"
        f"_marker = _TestPath({str(marker)!r})\n"
        "if not _marker.exists():\n"
        "    _marker.touch()\n"
        "    raise RuntimeError('reader crashed')\n",
        1,
    )
    module.write_text(text)


def test_launcher_refuses_when_service_file_reader_crashes(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    _service_file(state, {"state_dir": str(tmp_path / "adopted")})
    _crash_first_service_file_import(launcher)

    result = subprocess.run(
        [str(launcher)],
        env={"PATH": "/usr/bin:/bin", "HOME": str(_home(state)),
             "CORSIA_TEST_LAUNCHCTL": str(launcher.parent / "launchctl")},
        capture_output=True, text=True, timeout=30,
    )

    assert result.returncode == 0
    assert "refused to start" in result.stderr
    assert "no other state folder was opened" in result.stderr
    assert "ARGS=" not in result.stdout
    assert not (_app_dir(state) / "state").exists()


def test_launcher_logs_reader_crash_with_explicit_state(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    _service_file(state, {"state_dir": str(tmp_path / "adopted")})
    _crash_first_service_file_import(launcher)

    log = _launch(launcher, state)

    assert "service.json could not be read" in log
    # The reader's own error is kept, not only the launcher's summary of it.
    assert "RuntimeError: reader crashed" in log
    assert f"CORSIA_STATE_DIR={state}" in log
    assert "ARGS=-X gil=0 -m uvicorn" in log


def test_launcher_accepts_empty_service_file_without_unreadable_note(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    _service_file(state, {})
    default_state = _app_dir(state) / "state"

    log = _launch(launcher, default_state, home=_home(state), state_override=False)

    assert f"state_dir={default_state} " in log
    assert "ARGS=-X gil=0 -m uvicorn" in log
    assert "could not be read" not in log


def test_launcher_refuses_to_start_while_the_app_moves_the_data_folder(tmp_path):
    """T9: no start between the rename and the service.json rewrite."""
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    legacy = _home(state) / "Library" / "Application Support" / "com.cebertowicz.corsia"
    _service_file(state, {"state_dir": str(legacy), "workspace": "/w", "port": 18788})
    (_app_dir(state) / "state-move.json").write_text(json.dumps({"from": str(legacy), "step": "moved"}))

    result = subprocess.run(
        [str(launcher)],
        env={"PATH": "/usr/bin:/bin", "HOME": str(_home(state)),
             "CORSIA_TEST_LAUNCHCTL": str(launcher.parent / "launchctl")},
        capture_output=True, text=True, timeout=30,
    )

    assert result.returncode == 0
    assert "refused to start" in result.stderr and "moving its data folder" in result.stderr
    assert "ARGS=" not in result.stdout
    assert not legacy.exists()


def test_launcher_ignores_invalid_values(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path)
    state = tmp_path / "state"
    _service_file(state, {"workspace": "relative/path", "port": "80"})

    log = _launch(launcher, state)

    assert "CORSIA_WORKSPACE=unset" in log
    assert "BACKEND_PORT=unset" in log
    assert "invalid workspace value" in log and "invalid port value" in log


# The part of a start before service.log: service-start.log in the app log folder.

_REFUSED = "CORSIA bundled backend refused to start: "
_BEGAN = "CORSIA bundled backend: start began"


def _start_log(state: Path) -> Path:
    return _home(state) / "Library" / "Logs" / "CORSIA" / "service-start.log"


def _service_log(state: Path) -> Path:
    from infra.log_files import logs_dir

    return logs_dir(state, home=_home(state)) / "service.log"


def _environment(launcher: Path, state: Path) -> dict[str, str]:
    return {"PATH": "/usr/bin:/bin", "HOME": str(_home(state)),
            "CORSIA_TEST_LAUNCHCTL": str(launcher.parent / "launchctl")}


def _run_bare(launcher: Path, state: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(launcher)], env={**_environment(launcher, state), **env},
        capture_output=True, text=True, timeout=30,
    )


def _refusal(launcher: Path, state: Path, kind: str) -> str:
    """Arrange one of the three early refusals and return the reason it must keep."""
    if kind == "moving":
        _service_file(state, {"workspace": "/w"})
        (_app_dir(state) / "state-move.json").write_text("{}")
        return "the app is moving its data folder"
    if kind == "damaged":
        _service_file(state, "{not json")
    else:
        _service_file(state, {"state_dir": str(state)})
        _crash_first_service_file_import(launcher)
    return "so no other state folder was opened"


@pytest.mark.parametrize("kind", ["moving", "damaged", "crashed"])
def test_launcher_keeps_the_reason_for_an_early_refusal(tmp_path, kind):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    reason = _refusal(launcher, state, kind)
    _start_log(state).parent.mkdir(parents=True)
    _start_log(state).write_text(_REFUSED + "an older start\n")

    result = _run_bare(launcher, state)

    assert result.returncode == 0
    kept = _start_log(state).read_text()
    last = kept.splitlines()[-1]
    assert last.startswith(_REFUSED) and reason in last
    assert last == result.stderr.splitlines()[-1]
    assert "an older start" not in kept
    assert ("RuntimeError: reader crashed" in kept) is (kind == "crashed")


def test_launcher_marks_the_new_start_after_an_older_refusal(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    _refusal(launcher, state, "moving")
    assert _run_bare(launcher, state).returncode == 0
    (_app_dir(state) / "state-move.json").unlink()
    _service_log(state).parent.mkdir(parents=True)
    _service_log(state).write_text(_REFUSED + "an older start\n")

    log = _launch(launcher, state)

    assert not _start_log(state).exists()
    # The refusal before this start is kept, and the new start's line follows it.
    assert log.splitlines()[1:4] == [
        "CORSIA bundled backend: the start before this one said:",
        _REFUSED + "the app is moving its data folder",
        _BEGAN,
    ]
    assert log.count("the start before this one said") == 1


def test_launcher_says_nothing_of_an_earlier_start_that_left_nothing(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    _start_log(state).parent.mkdir(parents=True)
    _start_log(state).touch()

    assert _launch(launcher, state).splitlines()[0] == _BEGAN


def test_launcher_early_exit_leaves_an_empty_start_log(tmp_path):
    contents = tmp_path / "CORSIA.app" / "Contents"
    launcher = _bundle_with_recording_python(contents)
    state = tmp_path / "state"
    _start_log(state).parent.mkdir(parents=True)
    _start_log(state).write_text(_REFUSED + "an older start\n")
    (contents / "Info.plist").unlink()

    assert _run_bare(launcher, state).returncode == 1
    assert _start_log(state).read_text() == ""


def test_launcher_second_start_while_the_first_is_still_going(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    _service_file(state, {})
    reading, release = tmp_path / "reading", tmp_path / "release"
    module = launcher.parent.parent / "backend" / "infra" / "service_file.py"
    module.write_text(module.read_text().replace(
        "from __future__ import annotations\n",
        "from __future__ import annotations\n"
        "import pathlib as _p, time as _t\n"
        f"_p.Path({str(reading)!r}).touch()\n"
        f"while not _p.Path({str(release)!r}).exists(): _t.sleep(0.02)\n",
        1,
    ))
    first = subprocess.Popen(
        [str(launcher)],
        env={**_environment(launcher, state), "CORSIA_STATE_DIR": str(state)},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 20
        while not reading.exists():
            assert time.monotonic() < deadline
            time.sleep(0.02)
        (_app_dir(state) / "state-move.json").write_text("{}")
        second = _run_bare(launcher, state)
        assert _start_log(state).read_text() == second.stderr
    finally:
        release.touch()
        first.wait(timeout=30)

    assert first.returncode == 0
    lines = _service_log(state).read_text().splitlines()
    assert not _start_log(state).exists()
    assert lines.index(_REFUSED + "the app is moving its data folder") < lines.index(_BEGAN)


@pytest.mark.parametrize("blocked", ["closed-folder", "closed-file-in-closed-folder", "directory", "not-a-folder"])
@pytest.mark.parametrize("kind", ["moving", "damaged", "good"])
def test_launcher_start_is_unchanged_when_the_start_log_cannot_be_written(tmp_path, blocked, kind):
    if blocked == "not-a-folder" and kind == "good" and sys.platform == "darwin":
        pytest.skip("a good start needs the log folder, with or without the start log")
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    reason = ""
    if kind == "good":
        _service_file(state, {"port": 18788})
    else:
        reason = _refusal(launcher, state, kind)
    # The instance's own log stays usable; only the start log is blocked.
    _service_log(state).parent.mkdir(parents=True)
    _service_log(state).touch()
    folder = _start_log(state).parent
    folder.mkdir(parents=True, exist_ok=True)
    closed = []
    if blocked == "directory":
        _start_log(state).mkdir()
    elif blocked == "not-a-folder":
        shutil.rmtree(folder)
        folder.write_text("a file where the folder belongs")
    else:
        if blocked == "closed-file-in-closed-folder":
            _start_log(state).write_text("")
            closed.append(_start_log(state))
            _start_log(state).chmod(0o400)
        closed.append(folder)
        folder.chmod(0o500)
    extra = {"CORSIA_STATE_DIR": str(state)} if kind == "good" else {}
    try:
        result = _run_bare(launcher, state, **extra)
    finally:
        for path in reversed(closed):
            path.chmod(0o700)

    assert result.returncode == 0, result.stderr
    if kind == "good":
        log = _service_log(state).read_text()
        assert "ARGS=-X gil=0 -m uvicorn" in log and "BACKEND_PORT=18788" in log
        assert "could not be read" not in log
    else:
        last = result.stderr.splitlines()[-1]
        assert last.startswith(_REFUSED) and reason in last


@pytest.mark.parametrize("closed_folder", [False, True])
def test_launcher_never_writes_through_a_start_log_symlink(tmp_path, closed_folder):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    _refusal(launcher, state, "moving")
    target = tmp_path / "target"
    target.write_text("untouched")
    folder = _start_log(state).parent
    folder.mkdir(parents=True)
    _start_log(state).symlink_to(target)
    if closed_folder:
        folder.chmod(0o500)
    try:
        result = _run_bare(launcher, state)
    finally:
        folder.chmod(0o700)

    assert result.returncode == 0
    assert target.read_text() == "untouched"
    assert _start_log(state).is_symlink() is closed_folder


def test_launcher_refuses_as_before_when_the_start_log_closes_under_it(tmp_path):
    """The file opens at the top of the start and refuses the write that follows."""
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    _service_file(state, "{not json")
    module = launcher.parent.parent / "backend" / "infra" / "service_file.py"
    module.write_text(module.read_text().replace(
        "from __future__ import annotations\n",
        "from __future__ import annotations\n"
        f"import os as _os; _os.chmod({str(_start_log(state))!r}, 0o400)\n",
        1,
    ))

    result = _run_bare(launcher, state)

    assert result.returncode == 0, result.stderr
    assert result.stderr.splitlines()[-1].startswith(_REFUSED)
    assert _start_log(state).read_text() == ""


def test_launcher_starts_when_the_start_log_cannot_be_read_back(tmp_path):
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    _start_log(state).parent.mkdir(parents=True)
    _start_log(state).touch()
    _start_log(state).chmod(0o200)

    assert "ARGS=-X gil=0 -m uvicorn" in _launch(launcher, state)


def test_launcher_refuses_as_before_when_no_file_can_grow(tmp_path):
    """A full disk, stood in for by a file size limit of zero."""
    launcher = _bundle_with_recording_python(tmp_path / "CORSIA.app" / "Contents")
    state = tmp_path / "state"
    _refusal(launcher, state, "moving")

    result = subprocess.run(
        ["/bin/sh", "-c", 'trap "" XFSZ; ulimit -f 0; exec "$1"', "sh", str(launcher)],
        env=_environment(launcher, state), capture_output=True, text=True, timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert result.stderr.splitlines()[-1] == _REFUSED + "the app is moving its data folder"
    assert _start_log(state).read_text() == ""
