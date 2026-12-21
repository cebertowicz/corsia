"""CLI lifecycle decisions distinguish a stalled listener from a refused connection."""
from pathlib import Path
import os
import subprocess
import plistlib
import sys

import pytest

from service_script_fixtures import fake_checkout, run_bash


PREAMBLE = r'''
BACKEND_PORT=9999
source scripts/corsia.d/runtime.sh
source scripts/corsia.d/service.sh
source scripts/corsia.d/app_mode.sh
curl() { return "$CURL_RC"; }
warn() { printf 'WARN %s\n' "$*"; }
ok() { printf 'OK %s\n' "$*"; }
fail() { printf 'FAIL %s\n' "$*"; }
backend_pids() { :; }
'''


@pytest.mark.parametrize(('code', 'state'), [(0, 'healthy'), (7, 'down'), (22, 'unhealthy'), (28, 'unhealthy'), (52, 'unhealthy'), (56, 'unhealthy')])
def test_probe_classifies_curl_exit_codes(code, state):
    result = run_bash(PREAMBLE + 'backend_listener_state\n', env={'CURL_RC': str(code)})
    assert result.returncode == 0
    assert result.stdout.strip() == state


@pytest.mark.parametrize('code', [7, 28])
def test_start_does_not_replace_a_stalled_backend(tmp_path: Path, code: int):
    result = run_bash(PREAMBLE + r'''
require_port_served_by_this_checkout() { :; }
resolve_bind_host() { printf 127.0.0.1; }
kill() { printf 'KILL\n'; }
env() { printf 'START\n'; }
BACKEND_DIR="$TEST_DIR"
BACKEND_LOG="$TEST_DIR/backend.log"
start_backend
wait
''', env={'CURL_RC': str(code), 'TEST_DIR': str(tmp_path)})
    assert result.returncode == 0, result.stderr
    if code == 28:
        assert 'running but not answering health' in result.stdout
        assert not (tmp_path / 'backend.log').exists()
        assert 'KILL' not in result.stdout
    else:
        assert (tmp_path / 'backend.log').read_text() == 'START\n'


@pytest.mark.parametrize('code', [7, 28])
def test_unmanaged_ownership_guard_treats_stalled_backend_as_alive(code: int):
    result = run_bash(PREAMBLE + 'require_no_unmanaged_backend\n', env={'CURL_RC': str(code)})
    assert result.returncode == (0 if code == 7 else 1)
    assert ('refusing to race it' in result.stdout) == (code == 28)


@pytest.mark.parametrize('code', [7, 28])
def test_rollback_proceeds_when_backend_is_not_answering(code: int):
    result = run_bash(PREAMBLE + r'''
_corsia_app_bundle=/unused
app_mode_generation() { printf 1; }
app_mode_report_update() { return 1; }
service_is_loaded() { return 1; }
app_mode_data_outgrew() { return 1; }
app_mode_update_binary() { printf 'ROLLBACK\n'; return 1; }
app_mode_rollback_swapped_update /unused old
''', env={'CURL_RC': str(code)})
    assert result.returncode == 1
    assert 'left in place' not in result.stdout
    assert 'ROLLBACK' in result.stdout


APP_STUBS = r'''
_corsia_app_bundle="$BUNDLE"
PYTHON="$TEST_PYTHON"
FORCE=false
service_is_loaded() { return 0; }
service_installed() { return 0; }
service_domain() { printf gui/1; }
service_label() { printf test; }
service_definition_path() { printf /unused; }
require_owned_service_definition() { app_mode_require_owned_service; }
service_loaded_pid() { :; }
bootout_service_and_wait() { printf 'STOPPED\n'; }
launchctl() {
    if [ "$1" = print ]; then printf '{\n path = %s/Contents/Library/LaunchAgents/test.plist\n}\n' "$BUNDLE";
    else printf 'RESTARTED\n'; fi
}
curl() {
    case "$*" in
      *api/version*) if [ "${OTHER_VERSION:-}" = 1 ]; then printf '{"backend":{"generation":"other"}}'; else return 28; fi ;;
      *) return 28 ;;
    esac
}
'''


@pytest.mark.parametrize('action', ['app_mode_require_owned_service', 'app_mode_service_restart', 'service_stop'])
@pytest.mark.parametrize('other', [False, True])
def test_app_owned_stalled_service_actions(tmp_path: Path, action: str, other: bool):
    bundle = tmp_path / 'CORSIA.app'
    info = bundle / 'Contents' / 'Info.plist'
    info.parent.mkdir(parents=True)
    info.write_bytes(plistlib.dumps({'CFBundleShortVersionString': '1', 'CFBundleVersion': '2'}))
    result = run_bash(PREAMBLE + APP_STUBS + action + '\n', env={
        'BUNDLE': str(bundle), 'TEST_PYTHON': sys.executable, 'OTHER_VERSION': '1' if other else '0'})
    assert result.returncode == (1 if other else 0), result.stdout + result.stderr
    if other:
        assert 'version other' in result.stdout
    elif action == 'app_mode_service_restart':
        assert 'RESTARTED' in result.stdout
    elif action == 'service_stop':
        assert 'STOPPED' in result.stdout


def test_source_restart_with_stalled_backend_and_missing_pid_does_not_launch(tmp_path: Path):
    result = run_bash(PREAMBLE + r'''
FORCE=true
BACKEND_DIR="$TEST_DIR"
BACKEND_LOG="$TEST_DIR/backend.log"
service_installed() { return 1; }
resolve_bind_host() { printf 127.0.0.1; }
sleep() { :; }
wait_for_backend_health() { return 1; }
env() { printf 'STARTED\n'; }
bounce_server
''', env={'CURL_RC': '28', 'TEST_DIR': str(tmp_path)})
    assert result.returncode != 0
    assert not (tmp_path / 'backend.log').exists()
    assert 'STARTED' not in result.stdout


def test_source_restart_stops_owned_stalled_backend(tmp_path: Path):
    marker = tmp_path / 'running'
    marker.touch()
    result = run_bash(PREAMBLE + r'''
FORCE=true
BACKEND_DIR="$TEST_DIR"
BACKEND_LOG="$TEST_DIR/backend.log"
service_installed() { return 1; }
backend_pids() { [ ! -f "$MARKER" ] || printf 123; }
backend_pid_serves_this_checkout() { return 0; }
backend_pid_working_directory() { printf '%s' "$BACKEND_DIR"; }
same_directory() { return 0; }
service_is_loaded() { return 1; }
curl() { [ -f "$MARKER" ] && return 28; return 7; }
kill() { if [ "$1" = -0 ]; then [ -f "$MARKER" ]; else rm -f "$MARKER"; fi; }
resolve_bind_host() { printf 127.0.0.1; }
sleep() { :; }
env() { printf 'STARTED\n'; }
wait_for_backend_health() { return 0; }
prove_backend_replaced() { return 0; }
print_backend_status() { :; }
bounce_server
wait
''', env={'CURL_RC': '28', 'TEST_DIR': str(tmp_path), 'MARKER': str(marker)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert not marker.exists()
    assert (tmp_path / 'backend.log').read_text() == 'STARTED\n'


@pytest.mark.parametrize(('code', 'message'), [(0, 'CORSIA backend :'), (7, 'CORSIA backend not running'), (28, 'running but not answering health')])
def test_status_reports_listener_state(tmp_path: Path, code: int, message: str):
    checkout = fake_checkout(tmp_path / 'checkout')
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    curl = bin_dir / 'curl'
    curl.write_text(f'#!/bin/sh\nexit {code}\n')
    curl.chmod(0o755)
    env = {**os.environ, 'PATH': f'{bin_dir}:/usr/bin:/bin', 'HOME': str(tmp_path),
           'CORSIA_WORKSPACE': str(tmp_path / 'workspace'), 'CORSIA_STATE_DIR': str(tmp_path / 'state'),
           'CORSIA_TEST_MODE': '1', 'CORSIA_ANALYTICS_DISABLE': '1', 'BACKEND_PORT': '9999'}
    result = subprocess.run(['bash', str(checkout / 'scripts/corsia'), 'status'], env=env,
                            text=True, capture_output=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert message in result.stdout
