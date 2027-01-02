from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from held_shell import END_WITH_TEST
from service_script_fixtures import (  # noqa: F401
    REPO_ROOT,
    isolated_launch_agents_dir,
    run_bash as _run_bash,
)


def test_lifecycle_child_releases_exact_operation_on_late_nonzero_exit(
    tmp_path: Path,
) -> None:
    trace = tmp_path / "late-exit.log"
    operation_id = "f" * 32
    result = _run_bash(
        """
warn() { :; }
BACKEND_PORT=9999
CORSIA_RESTART_OPERATION_ID="$OPERATION_ID"
source scripts/corsia.d/runtime.sh
current_drain_url() { printf 'owned-drain-url'; }
cancel_failed_drain() {
    printf 'cancel %s %s\\n' "$1" "$2" >> "$TRACE"
}
late_failure() {
    printf 'child-started\\n' >> "$TRACE"
    return 9
}
run_owned_restart_lifecycle late_failure
""",
        env={"OPERATION_ID": operation_id, "TRACE": str(trace)},
    )

    assert result.returncode == 9
    assert trace.read_text().splitlines() == [
        "child-started",
        f"cancel owned-drain-url {operation_id}",
    ]


def test_manual_lifecycle_cleanup_uses_late_operation_without_hiding_errexit(
    tmp_path: Path,
) -> None:
    """A direct CLI owner releases the operation acquired inside its command."""
    trace = tmp_path / "manual-late-exit.log"
    operation_id = "e" * 32
    result = _run_bash(
        """
set -e
warn() { :; }
BACKEND_PORT=9999
source scripts/corsia.d/runtime.sh
current_drain_url() { printf 'owned-drain-url'; }
cancel_failed_drain() {
    printf 'cancel %s %s\\n' "$1" "$2" >> "$TRACE"
}
acquire_then_fail() {
    export CORSIA_RESTART_OPERATION_ID="$OPERATION_ID"
    printf 'before-failure\\n' >> "$TRACE"
    false
    printf 'after-failure\\n' >> "$TRACE"
}
run_owned_restart_lifecycle acquire_then_fail
""",
        env={"OPERATION_ID": operation_id, "TRACE": str(trace)},
    )

    assert result.returncode != 0
    assert trace.read_text().splitlines() == [
        "before-failure",
        f"cancel owned-drain-url {operation_id}",
    ]


def test_prebound_predecessor_steering_uses_ready_owner(
    tmp_path: Path,
) -> None:
    """A pre-acquired predecessor operation lets its /ready endpoint decide."""
    trace = tmp_path / "prebound-steering.log"
    clock = tmp_path / "clock"
    clock.write_text("0")
    operation_id = "a" * 32
    result = _run_bash(
        """
warn() { :; }
ok() { :; }
BACKEND_PORT=9999
CORSIA_TOKEN=fixture-token
CORSIA_RESTART_OPERATION_ID="$OPERATION_ID"
source scripts/corsia.d/runtime.sh
runtime_epoch_seconds() {
    now=$(cat "$CLOCK")
    now=$((now + 1))
    printf '%s' "$now" > "$CLOCK"
    printf '%s' "$now"
}
sleep() { :; }
CORSIA_DRAIN_MAX_WAIT=3
curl() {
    printf '%s\n' "$*" >> "$CURL_TRACE"
    case " $* " in
        *" -X POST "*"/api/system/drain/ready?"*)
            printf '{"ok":true,"operation_id":"%s"}\n200' "$OPERATION_ID"
            ;;
        *" -X DELETE "*) return 0 ;;
        *" -X POST "*"/api/system/drain/hard-cap?"*) return 22 ;;
        *)
            printf '{"active":true,"phase":"steering","activeProcesses":0,"operation_id":"%s"}' "$OPERATION_ID"
            ;;
    esac
}
drain_and_wait restart 9999
""",
        env={
            "CLOCK": str(clock),
            "CURL_TRACE": str(trace),
            "OPERATION_ID": operation_id,
        },
    )

    assert result.returncode == 0, result.stderr
    calls = trace.read_text().splitlines()
    assert sum("/api/system/drain/ready?" in call for call in calls) == 1
    assert not any(
        "-X POST" in call
        and "/api/system/drain?" in call
        and "/api/system/drain/ready?" not in call
        for call in calls
    )
    assert not any("-X DELETE" in call for call in calls)


def test_cli_predecessor_steering_uses_ready_owner(
    tmp_path: Path,
) -> None:
    """The old backend's settled steering phase is accepted by its /ready owner."""
    trace = tmp_path / "cli-steering.log"
    clock = tmp_path / "clock"
    clock.write_text("0")
    result = _run_bash(
        """
warn() { :; }
ok() { :; }
BACKEND_PORT=9999
CORSIA_TOKEN=fixture-token
source scripts/corsia.d/runtime.sh
runtime_epoch_seconds() {
    now=$(cat "$CLOCK")
    now=$((now + 1))
    printf '%s' "$now" > "$CLOCK"
    printf '%s' "$now"
}
sleep() { :; }
CORSIA_DRAIN_MAX_WAIT=3
curl() {
    printf '%s\n' "$*" >> "$CURL_TRACE"
    case " $* " in
        *" -X POST "*"/api/system/drain/ready?"*)
            printf '{"ok":true,"operation_id":"%s"}\n200' "$operation_id"
            ;;
        *" -X POST "*"/api/system/drain/hard-cap?"*) return 22 ;;
        *" -X POST "*"/api/system/drain?"*)
            printf '{"ok":true,"active":true,"activeProcesses":0,"phase":"steering","operation_id":"%s"}\n200' "$operation_id"
            ;;
        *" -X DELETE "*) return 0 ;;
        *)
            printf '{"active":true,"activeProcesses":0,"phase":"steering","operation_id":"%s"}' "$operation_id"
            ;;
    esac
}
drain_and_wait restart 9999
""",
        env={"CLOCK": str(clock), "CURL_TRACE": str(trace)},
    )

    assert result.returncode == 0, result.stderr
    calls = trace.read_text().splitlines()
    assert sum(
        "-X POST" in call
        and "/api/system/drain?" in call
        and "/api/system/drain/ready?" not in call
        for call in calls
    ) == 1
    assert sum("/api/system/drain/ready?" in call for call in calls) == 1
    assert not any("-X DELETE" in call for call in calls)


def test_manual_drain_rechecks_after_transient_ready_conflict(
    tmp_path: Path,
) -> None:
    """A stale zero-work observation keeps its owner and returns to bounded polling."""
    trace = tmp_path / "curl.log"
    ready_attempts = tmp_path / "ready-attempts"
    ready_attempts.write_text("0")
    operation_id = "b" * 32
    result = _run_bash(
        """
warn() { :; }
ok() { :; }
BACKEND_PORT=9999
CORSIA_TOKEN=[REDACTED]
CORSIA_RESTART_OPERATION_ID="$OPERATION_ID"
source scripts/corsia.d/runtime.sh
sleep() { :; }
curl() {
    printf '%s\\n' "$*" >> "$CURL_TRACE"
    case " $* " in
        *" -X POST "*"/api/system/drain/ready?"*)
            count=$(( $(cat "$READY_ATTEMPTS") + 1 ))
            printf '%s' "$count" > "$READY_ATTEMPTS"
            if [ "$count" -eq 1 ]; then
                printf '%s\n409' '{"detail":"restart operation is not quiescent"}'
                return 0
            fi
            printf '{"ok":true,"operation_id":"%s"}\n200' "$OPERATION_ID"
            ;;
        *" -X DELETE "*) return 0 ;;
        *)
            phase=steering
            if [ "$(cat "$READY_ATTEMPTS")" -gt 0 ]; then
                phase=draining
            fi
            printf '{"active":true,"activeProcesses":0,"phase":"%s","operation_id":"%s"}' "$phase" "$OPERATION_ID"
            ;;
    esac
}
drain_and_wait restart 9999
""",
        env={
            "CURL_TRACE": str(trace),
            "OPERATION_ID": operation_id,
            "READY_ATTEMPTS": str(ready_attempts),
        },
    )

    assert result.returncode == 0, result.stderr
    calls = trace.read_text().splitlines()
    assert ready_attempts.read_text() == "2"
    assert sum("/api/system/drain/ready?" in call for call in calls) == 2
    assert sum(
        "-X " not in call and "/api/system/drain?" in call for call in calls
    ) == 2
    assert not any("-X DELETE" in call for call in calls)


def test_manual_drain_cancels_same_body_from_non_409_http_failure(
    tmp_path: Path,
) -> None:
    """The quiescence detail does not mask a different HTTP status."""
    trace = tmp_path / "curl.log"
    operation_id = "c" * 32
    result = _run_bash(
        """
warn() { :; }
ok() { :; }
BACKEND_PORT=9999
CORSIA_TOKEN=[REDACTED]
CORSIA_RESTART_OPERATION_ID="$OPERATION_ID"
source scripts/corsia.d/runtime.sh
curl() {
    printf '%s\\n' "$*" >> "$CURL_TRACE"
    case " $* " in
        *" -X POST "*"/api/system/drain/ready?"*)
            printf '%s\n500' '{"detail":"restart operation is not quiescent"}'
            return 0
            ;;
        *" -X DELETE "*) return 0 ;;
        *)
            printf '{"active":true,"activeProcesses":0,"phase":"draining","operation_id":"%s"}' "$OPERATION_ID"
            ;;
    esac
}
drain_and_wait restart 9999
""",
        env={"CURL_TRACE": str(trace), "OPERATION_ID": operation_id},
    )

    assert result.returncode != 0
    calls = trace.read_text().splitlines()
    assert sum("/api/system/drain/ready?" in call for call in calls) == 1
    assert sum("-X DELETE" in call for call in calls) == 1


@pytest.mark.parametrize(
    ("ready_output", "ready_status"),
    [
        ("", "28"),
        ('{"ok":true}\nnot-a-status', "0"),
        ("not-json\n200", "0"),
        ('{"detail":"restart operation changed"}\n409', "0"),
    ],
)
def test_manual_drain_cancels_ready_transport_or_malformed_response(
    tmp_path: Path,
    ready_output: str,
    ready_status: str,
) -> None:
    """Transport and malformed /ready results remain terminal exact failures."""
    trace = tmp_path / "curl.log"
    operation_id = "d" * 32
    result = _run_bash(
        """
warn() { :; }
ok() { :; }
BACKEND_PORT=9999
CORSIA_TOKEN=[REDACTED]
CORSIA_RESTART_OPERATION_ID="$OPERATION_ID"
source scripts/corsia.d/runtime.sh
curl() {
    printf '%s\n' "$*" >> "$CURL_TRACE"
    case " $* " in
        *" -X POST "*"/api/system/drain/ready?"*)
            printf '%s' "$READY_OUTPUT"
            return "$READY_STATUS"
            ;;
        *" -X DELETE "*) return 0 ;;
        *)
            printf '{"active":true,"phase":"steering","activeProcesses":0,"operation_id":"%s"}' "$OPERATION_ID"
            ;;
    esac
}
drain_and_wait restart 9999
""",
        env={
            "CURL_TRACE": str(trace),
            "OPERATION_ID": operation_id,
            "READY_OUTPUT": ready_output,
            "READY_STATUS": ready_status,
        },
    )

    assert result.returncode != 0
    calls = trace.read_text().splitlines()
    assert sum("/api/system/drain/ready?" in call for call in calls) == 1
    assert sum("-X DELETE" in call for call in calls) == 1


def test_drain_completes_when_the_path_has_no_working_python3(tmp_path: Path) -> None:
    """A Mac without the developer tools has only a python3 that fails."""
    trace = tmp_path / "curl.log"
    ready_attempts = tmp_path / "ready-attempts"
    ready_attempts.write_text("0")
    broken_bin = tmp_path / "bin"
    broken_bin.mkdir()
    broken_python = broken_bin / "python3"
    broken_python.write_text("#!/bin/sh\nexit 72\n")
    broken_python.chmod(0o755)
    result = _run_bash(
        """
warn() { printf 'warn %s\\n' "$*" >&2; }
ok() { :; }
BACKEND_PORT=9999
CORSIA_TOKEN=unused
CORSIA_DRAIN_MAX_WAIT=30
unset CORSIA_RESTART_OPERATION_ID
source scripts/corsia.d/runtime.sh
sleep() { :; }
curl() {
    printf '%s\\n' "$*" >> "$CURL_TRACE"
    case " $* " in
        *" -X POST "*"/api/system/drain/ready?"*)
            count=$(( $(cat "$READY_ATTEMPTS") + 1 ))
            printf '%s' "$count" > "$READY_ATTEMPTS"
            if [ "$count" -eq 1 ]; then
                printf '%s\n409' '{"detail":"restart operation is not quiescent"}'
                return 0
            fi
            printf '{"ok":true,"operation_id":"%s"}\n200' "$CORSIA_RESTART_OPERATION_ID"
            ;;
        *" -X POST "*"/api/system/drain?"*)
            local request="$*" requested
            requested="${request##*\\"operation_id\\":\\"}"
            printf '{"ok":true,"operation_id":"%s"}\n200' "${requested%%\\"*}"
            ;;
        *" -X DELETE "*) return 0 ;;
        *)
            printf '{"active":true,"activeProcesses":0,"phase":"draining","operation_id":"%s"}' \
                "$CORSIA_RESTART_OPERATION_ID"
            ;;
    esac
}
drain_and_wait restart 9999
""",
        env={
            "CURL_TRACE": str(trace),
            "PATH": f"{broken_bin}{os.pathsep}{os.environ['PATH']}",
            "READY_ATTEMPTS": str(ready_attempts),
        },
    )

    assert result.returncode == 0, result.stderr
    assert ready_attempts.read_text() == "2"
    assert "-X DELETE" not in trace.read_text()


def test_drain_poll_accepts_the_real_operation_status_payload(
    tmp_path: Path,
    isolated_db,
) -> None:
    """The shell's poll parser reads the real caller-scoped drain payload."""
    import json

    from automation import self_restart
    from infra.drain import get_drain_status

    operation_id = self_restart.try_acquire(None, "steve", None, None, "update", kind="update")
    assert operation_id is not None
    payload = json.dumps(get_drain_status(user_id="steve"))
    trace = tmp_path / "curl.log"
    result = _run_bash(
        """
warn() { printf 'warn %s\\n' "$*" >&2; }
ok() { :; }
BACKEND_PORT=9999
CORSIA_TOKEN=[REDACTED]
CORSIA_RESTART_OPERATION_ID="$OPERATION_ID"
source scripts/corsia.d/runtime.sh
sleep() { :; }
curl() {
    printf '%s\\n' "$*" >> "$CURL_TRACE"
    case " $* " in
        *" -X POST "*"/api/system/drain/ready?"*)
            printf '{"ok":true,"operation_id":"%s"}\\n200' "$OPERATION_ID"
            ;;
        *" -X DELETE "*) return 0 ;;
        *) printf '%s' "$PAYLOAD" ;;
    esac
}
drain_and_wait restart 9999
""",
        env={"CURL_TRACE": str(trace), "OPERATION_ID": operation_id, "PAYLOAD": payload},
    )

    assert result.returncode == 0, result.stderr
    calls = trace.read_text().splitlines()
    assert sum("/api/system/drain/ready?" in call for call in calls) == 1
    assert not any("-X DELETE" in call for call in calls)

    assert self_restart.abort_operation(operation_id, error="stopped", failure_code="build_failed")
    settled = get_drain_status(user_id="steve")
    assert settled["active"] is False
    assert settled["activeProcesses"] == 0


def test_forced_service_stop_uses_the_same_bounded_launchd_owner(
    tmp_path: Path,
    isolated_launch_agents_dir: Path,
) -> None:
    trace = tmp_path / "launchctl.log"
    (isolated_launch_agents_dir / "com.corsia.prod.plist").write_text(
        "installed plist\n"
    )
    result = _run_bash(
        """
warn() { :; }
ok() { :; }
fail() { :; }
BACKEND_PORT=9999
FORCE=true
source scripts/corsia.d/service.sh
require_owned_service_definition() { return 0; }
# The installed file above is a sentinel, not a real plist: this test owns the
# bounded launchd teardown, and identity is proved at its own seam.
service_installed() { return 0; }
service_is_loaded() { return 0; }
service_domain() { printf 'gui/501'; }
service_label() { printf 'com.corsia.prod'; }
drain_and_wait() { printf 'unexpected drain\\n' >> "$LAUNCHCTL_TRACE"; }
launchctl_bootout_wait() {
    printf 'bootout %s bound=%s\\n' "$1" "$SERVICE_PID_EXIT_WAIT_SECONDS" \
        >> "$LAUNCHCTL_TRACE"
}
service_stop
""",
        env={
            "LAUNCH_AGENTS_DIR": str(isolated_launch_agents_dir),
            "LAUNCHCTL_TRACE": str(trace),
        },
    )

    assert result.returncode == 0, result.stderr
    assert trace.read_text().splitlines() == [
        "bootout gui/501/com.corsia.prod bound=125",
    ]


# The real lifecycle owner, drain wait, restart, stop and clean-up. Only the far
# end of curl, launchd and the plist checks are stand-ins.
_OWNED_LIFECYCLE = """
warn() { printf 'warn %s\\n' "$*"; }
ok() { :; }
fail() { printf 'fail %s\\n' "$*"; }
BACKEND_PORT=9999
CORSIA_TOKEN=dummy
FORCE=false
CORSIA_DRAIN_MAX_WAIT=60
source scripts/corsia.d/runtime.sh
source scripts/corsia.d/service.sh
sleep() { command sleep 0.1; }
curl() {
    local argument method=GET url="" body="" next=""
    for argument in "$@"; do
        case "$next" in method) method="$argument" ;; body) body="$argument" ;; esac
        next=""
        case "$argument" in
            -X) next=method ;;
            -d) next=body ;;
            http://*) url="$argument" ;;
        esac
    done
    if [ "$method" = POST ] && [ -n "$body" ] && [ ! -e "$OPERATION" ]; then
        body="${body##*\\"operation_id\\":\\"}"
        printf '%s' "${body%%\\"*}" > "$OPERATION"
    fi
    local operation_id
    operation_id="$(cat "$OPERATION" 2>/dev/null)"
    case "$method $url" in
        "GET "*/api/health) return 0 ;;
        "GET "*)
            printf '{"active":true,"activeProcesses":%s,"status":"in_flight","operation_id":"%s"}' \\
                "$ACTIVE" "$operation_id"
            [ "$ACTIVE" = 0 ] || : > "$REACHED"
            ;;
        "POST "*)
            printf '{"ok":true,"operation_id":"%s"}' "$operation_id"
            case " $* " in *" --write-out "*) printf '\\n200' ;; esac
            ;;
        "DELETE "*) printf '%s\\n' "${url##*operation_id=}" >> "$DELETES" ;;
    esac
}
require_owned_service_definition() { return 0; }
service_installed() { return 0; }
service_is_loaded() { return 0; }
service_loaded_pid() { printf '4242\\n'; }
backend_pids() { printf '4242\\n'; }
render_service_plist() { printf 'new plist\\n'; }
plutil() { return 0; }
"""


def _owned_lifecycle(tmp_path: Path, agents_dir: Path, body: str, *, active: int):
    (agents_dir / "com.corsia.prod.plist").write_text("installed plist\n")
    script = tmp_path / "owner.sh"
    script.write_text(_OWNED_LIFECYCLE + body)
    return subprocess.Popen(
        ["/bin/bash", str(script)],
        cwd=REPO_ROOT,
        env={
            **os.environ,
            "PYTHON": sys.executable,
            "BACKEND_LOG": str(tmp_path / "backend.log"),
            "ACTIVE": str(active),
            "OPERATION": str(tmp_path / "operation"),
            "REACHED": str(tmp_path / "reached"),
            "DELETES": str(tmp_path / "deletes"),
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )


def _signal_when_reached(process, reached: Path, signum: int, *, group: bool) -> str:
    deadline = time.monotonic() + 20
    while not reached.exists():
        assert process.poll() is None, process.communicate()[0]
        assert time.monotonic() < deadline, "the lifecycle never reached the wait"
        time.sleep(0.02)
    # A terminal sends Ctrl-C and its own closing to the whole process group.
    if group:
        os.killpg(process.pid, signum)
    else:
        os.kill(process.pid, signum)
    try:
        output = process.communicate(timeout=20)[0]
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
    assert process.returncode in {-signum, 128 + signum}, output
    return output


def _released(tmp_path: Path) -> list[str]:
    deletes = tmp_path / "deletes"
    return deletes.read_text().splitlines() if deletes.exists() else []


_SIGNALS = pytest.mark.parametrize(
    ("signum", "group"),
    [(signal.SIGINT, True), (signal.SIGTERM, False), (signal.SIGHUP, True)],
    ids=["ctrl-c", "terminate", "terminal-closed"],
)


@_SIGNALS
def test_signal_during_the_drain_wait_releases_the_exact_hold_once(
    tmp_path: Path, isolated_launch_agents_dir: Path, signum: int, group: bool
) -> None:
    process = _owned_lifecycle(
        tmp_path,
        isolated_launch_agents_dir,
        """
bootout_service_and_wait() { printf 'unexpected bootout\\n'; }
run_owned_restart_lifecycle service_restart
""",
        active=1,
    )
    output = _signal_when_reached(process, tmp_path / "reached", signum, group=group)

    assert "unexpected bootout" not in output
    assert _released(tmp_path) == [(tmp_path / "operation").read_text()]


@_SIGNALS
def test_signal_after_teardown_began_keeps_the_hold(
    tmp_path: Path, isolated_launch_agents_dir: Path, signum: int, group: bool
) -> None:
    process = _owned_lifecycle(
        tmp_path,
        isolated_launch_agents_dir,
        f"""
launchctl_bootout_wait() {{ : > "$REACHED"; while :; do {END_WITH_TEST}; sleep 1; done; }}
run_owned_restart_lifecycle service_restart
""",
        active=0,
    )
    _signal_when_reached(process, tmp_path / "reached", signum, group=group)

    assert (tmp_path / "operation").exists()
    assert _released(tmp_path) == []


def test_unconfirmed_restart_teardown_keeps_the_hold_through_the_clean_up(
    tmp_path: Path, isolated_launch_agents_dir: Path
) -> None:
    process = _owned_lifecycle(
        tmp_path,
        isolated_launch_agents_dir,
        """
launchctl_bootout_wait() { return 124; }
run_owned_restart_lifecycle service_restart
""",
        active=0,
    )
    output = process.communicate(timeout=20)[0]

    assert process.returncode == 1, output
    assert "ingress remains held" in output
    assert _released(tmp_path) == []


def test_unconfirmed_stop_teardown_releases_its_own_hold_once(
    tmp_path: Path, isolated_launch_agents_dir: Path
) -> None:
    """No restart follows a stop, so nothing else would settle its operation."""
    process = _owned_lifecycle(
        tmp_path,
        isolated_launch_agents_dir,
        """
launchctl_bootout_wait() { return 124; }
service_stop
""",
        active=0,
    )
    output = process.communicate(timeout=20)[0]

    assert process.returncode == 1, output
    assert "stop failed (bounded bootout exit 2)" in output
    assert _released(tmp_path) == [(tmp_path / "operation").read_text()]


def test_unconfirmed_prepared_restart_teardown_keeps_the_hold(
    tmp_path: Path, isolated_launch_agents_dir: Path
) -> None:
    process = _owned_lifecycle(
        tmp_path,
        isolated_launch_agents_dir,
        f"""
SELF_CHECKOUT={tmp_path}
begin_legacy_settings_drain() {{ return 2; }}
read_backend_start_iso() {{ echo before; }}
backend_listener_state() {{ echo healthy; }}
launchctl_bootout_wait() {{ return 124; }}
run_owned_restart_lifecycle restart_prepared
""",
        active=0,
    )
    output = process.communicate(timeout=20)[0]

    assert process.returncode == 1, output
    assert "bootout did not complete" in output
    assert (tmp_path / "operation").exists()
    assert _released(tmp_path) == []


def test_app_update_hands_its_begun_teardown_to_the_new_apps_script(tmp_path: Path) -> None:
    script = tmp_path / "CORSIA.app/Contents/Resources/scripts/corsia"
    script.parent.mkdir(parents=True)
    script.write_text('#!/bin/bash\necho "$1 stopping=${_corsia_update_stopping:-}"\n')
    script.chmod(0o755)
    result = _run_bash(
        """
warn() { :; }
ok() { :; }
fail() { printf 'fail %s\\n' "$*"; }
BACKEND_PORT=9999
FORCE=false
source scripts/corsia.d/runtime.sh
source scripts/corsia.d/service.sh
source scripts/corsia.d/app_mode.sh
_corsia_app_bundle="$BUNDLE"
require_owned_service_definition() { return 0; }
service_is_loaded() { return 1; }
require_no_unmanaged_backend() { return 0; }
is_backend_running() { return 0; }
app_mode_hold_update_lock() { return 0; }
app_mode_update_binary() { return 0; }
drain_and_wait() { return 0; }
run_owned_restart_lifecycle app_mode_swap_staged_update "$BUNDLE.staged"
""",
        env={"BUNDLE": str(tmp_path / "CORSIA.app")},
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[-1] == "restart-prepared stopping=1"
