"""CLI lifecycle decisions distinguish a stalled listener from a refused connection."""
from pathlib import Path
import errno
import json
import os
import select
import socket
import subprocess
import threading
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, HTTPServer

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


@pytest.mark.parametrize(('code', 'state'), [(0, 'healthy'), (7, 'down'), (22, 'down'), (28, 'unhealthy'), (52, 'down'), (56, 'down')])
def test_probe_classifies_curl_exit_codes(code, state):
    result = run_bash(PREAMBLE + 'backend_listener_state\n', env={'CURL_RC': str(code)})
    assert result.returncode == 0
    assert result.stdout.strip() == state


@pytest.mark.parametrize('code', [7, 28])
def test_start_does_not_replace_a_stalled_backend(tmp_path: Path, code: int):
    result = run_bash(PREAMBLE + r'''
require_port_served_by_this_checkout() { :; }
backend_pids() { printf 123; }
resolve_bind_host() { printf 127.0.0.1; }
kill() { printf 'KILL\n'; }
env() { printf 'START\n'; }
BACKEND_DIR="$TEST_DIR"
BACKEND_LOG="$TEST_DIR/backend.log"
service_installed() { return 1; }
wait_for_backend_health() { printf 'Starting CORSIA...\n'; return 0; }
start_server
''', env={'CURL_RC': str(code), 'TEST_DIR': str(tmp_path)})
    assert result.returncode != 0, result.stderr
    assert 'running on :9999 but not answering' in result.stdout
    assert 'Nothing was started' in result.stdout and 'corsia restart' in result.stdout
    assert 'Starting CORSIA' not in result.stdout
    assert not (tmp_path / 'backend.log').exists()
    assert 'KILL' not in result.stdout


def test_full_accept_queue_is_unhealthy_with_owned_pid():
    # Fill the actual queue: kernels may round the requested backlog up.
    # Linux leaves an extra connection pending; macOS may reject or reset it.
    with ExitStack() as stack:
        listener = stack.enter_context(socket.socket())
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        for _ in range(socket.SOMAXCONN + 2):
            client = stack.enter_context(socket.socket())
            client.setblocking(False)
            rc = client.connect_ex(listener.getsockname())
            if rc in (errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY):
                _, writable, _ = select.select([], [client], [], 3)
                if not writable or client.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR):
                    break
            elif rc != 0:
                break
        else:
            pytest.fail('listener accept queue did not fill')
        result = run_bash(r'''
source scripts/corsia.d/runtime.sh
BACKEND_PORT="$PORT"
backend_pids() { printf '123\n'; }
backend_listener_state
''', env={'PORT': str(port)})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'unhealthy'


def test_other_app_404_still_attempts_start(tmp_path: Path):
    class NotFound(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_error(404)

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), NotFound)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = run_bash(r'''
source scripts/corsia.d/runtime.sh
BACKEND_PORT="$PORT"
BACKEND_DIR="$TEST_DIR"
BACKEND_LOG="$TEST_DIR/backend.log"
backend_pids() { :; }
require_port_served_by_this_checkout() { :; }
resolve_bind_host() { printf 127.0.0.1; }
lifecycle_say() { :; }
env() { printf 'bind failure\n'; }
start_backend
wait
''', env={'PORT': str(server.server_port), 'TEST_DIR': str(tmp_path)})
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert result.returncode == 0, result.stderr
    assert (tmp_path / 'backend.log').read_text() == 'bind failure\n'


@pytest.mark.parametrize('action', ['start_backend', 'stop_direct_backend', 'bounce_server'])
def test_foreign_python_404_is_refused_before_lifecycle_action(tmp_path: Path, action: str):
    class NotFound(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_error(404)

        def log_message(self, *args):
            pass

    foreign = tmp_path / 'foreign'
    checkout = tmp_path / 'checkout'
    foreign.mkdir()
    checkout.mkdir()
    server = HTTPServer(('127.0.0.1', 0), NotFound)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = run_bash(r'''
source scripts/corsia.d/runtime.sh
BACKEND_PORT="$PORT"
BACKEND_DIR="$CHECKOUT"
FORCE=true
backend_pids() { printf '%s\n' "$TEST_PID"; }
backend_pid_working_directory() { printf '%s\n' "$FOREIGN"; }
service_installed() { return 1; }
service_is_loaded() { return 1; }
fail() { printf 'FAIL %s\n' "$*"; }
kill() { printf 'KILL\n'; }
env() { printf 'START\n'; }
''' + action + '\n', env={'PORT': str(server.server_port), 'CHECKOUT': str(checkout),
                              'FOREIGN': str(foreign), 'TEST_PID': str(os.getpid())})
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert result.returncode != 0
    assert 'another checkout' in result.stdout
    assert 'CORSIA is running' not in result.stdout
    assert 'KILL' not in result.stdout and 'START' not in result.stdout


@pytest.fixture
def unreachable_proxy():
    """Proxy settings for a proxy that answers 502, as one that can't reach this loopback does."""
    class Proxy(BaseHTTPRequestHandler):
        calls = 0

        def do_GET(self):
            type(self).calls += 1
            self.send_error(502)

        do_POST = do_DELETE = do_GET

        def log_message(self, *args):
            pass

    proxy = HTTPServer(('127.0.0.1', 0), Proxy)
    thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    thread.start()
    url = f'http://127.0.0.1:{proxy.server_port}'
    try:
        yield {'http_proxy': url, 'HTTP_PROXY': url, 'no_proxy': '', 'NO_PROXY': ''}
    finally:
        proxy.shutdown()
        proxy.server_close()
        thread.join()
    assert Proxy.calls == 0


def test_health_probe_bypasses_http_proxy(unreachable_proxy):
    # Select a port proven free immediately before probing it.
    with socket.socket() as closed:
        closed.bind(('127.0.0.1', 0))
        port = closed.getsockname()[1]
    result = run_bash(r'''
source scripts/corsia.d/runtime.sh
BACKEND_PORT="$PORT"
backend_pids() { :; }
backend_listener_state
''', env={'PORT': str(port), **unreachable_proxy})
    assert result.returncode == 0 and result.stdout.strip() == 'down'


@pytest.mark.parametrize(('action', 'request_line'), [
    ('app_mode_require_owned_service', 'GET /api/version'),
    ('read_backend_start_iso', 'GET /api/version'),
    ('print_backend_status', 'GET /api/version'),
    ('drain_operation_is_confirmed "$(current_drain_url)" op', 'GET /api/system/drain'),
    ('cancel_failed_drain "$(current_drain_url)" op', 'DELETE /api/system/drain'),
    ('stop_local_model_before_bootout "$BACKEND_PORT"', 'POST /api/system/stop-local-model'),
])
def test_healthy_backend_behind_a_proxy_can_be_managed(unreachable_proxy, action: str, request_line: str):
    seen = []
    sha = 'a' * 40

    class Healthy(BaseHTTPRequestHandler):
        def do_GET(self):
            self.rfile.read(int(self.headers.get('Content-Length') or 0))
            seen.append(f"{self.command} {self.path.partition('?')[0]}")
            body = json.dumps({
                'operation_id': 'op', 'status': 'in_flight',
                'backend': {'start_iso': 'then', 'generation': '1+1', 'full_hash': sha},
                'frontend': {'full_hash': sha},
            }).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_DELETE = do_GET

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Healthy)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = run_bash(r'''
source scripts/corsia.d/runtime.sh
source scripts/corsia.d/service.sh
source scripts/corsia.d/app_mode.sh
BACKEND_PORT="$PORT"
CORSIA_TOKEN=unused
PYTHON=python3
_corsia_app_bundle=/unused
backend_pids() { printf '123\n'; }
service_is_loaded() { return 0; }
service_managed() { return 1; }
launchctl() { :; }
app_mode_job_is_this_bundle() { cat > /dev/null; }
app_mode_generation() { printf '1+1'; }
[ "$(backend_listener_state)" = healthy ] || exit 9
''' + action + '\n', env={'PORT': str(server.server_port), **unreachable_proxy})
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert result.returncode == 0, result.stdout + result.stderr
    assert request_line in seen


@pytest.mark.parametrize('code', [7, 28])
def test_unmanaged_ownership_guard_treats_stalled_backend_as_alive(code: int):
    result = run_bash(PREAMBLE + 'require_no_unmanaged_backend\n', env={'CURL_RC': str(code)})
    assert result.returncode == (0 if code == 7 else 1)
    assert ('port 9999 is in use or its health check timed out; refusing to race it' in result.stdout) == (code == 28)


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


def test_source_restart_with_stalled_backend_and_missing_pid_does_not_launch(tmp_path: Path):
    result = run_bash(PREAMBLE + r'''
FORCE=true
BACKEND_DIR="$TEST_DIR"
BACKEND_LOG="$TEST_DIR/backend.log"
service_installed() { return 1; }
resolve_bind_host() { printf 127.0.0.1; }
sleep() { :; }
wait_for_backend_health() { printf 'HEALTH WAIT\n'; return 0; }
env() { printf 'STARTED\n'; }
bounce_server
''', env={'CURL_RC': '28', 'TEST_DIR': str(tmp_path)})
    assert result.returncode != 0
    assert not (tmp_path / 'backend.log').exists()
    assert 'STARTED' not in result.stdout
    assert 'HEALTH WAIT' not in result.stdout
    assert 'could not be found' in result.stdout and 'stop it by hand' in result.stdout


def test_failed_stop_releases_drain_hold_when_pid_missing():
    result = run_bash(PREAMBLE + r'''
FORCE=false
service_installed() { return 1; }
require_port_served_by_this_checkout() { return 0; }
resolve_bind_host() { printf 127.0.0.1; }
is_backend_running() { return 0; }
read_backend_start_iso() { printf 'before'; }
drain_and_wait() { printf 'DRAIN\n'; }
current_drain_url() { printf 'hold'; }
cancel_failed_drain() { printf 'RELEASE %s\n' "$1"; }
wait_for_backend_health() { printf 'WAIT\n'; }
bounce_server
''', env={'CURL_RC': '28'})
    assert result.returncode != 0
    assert 'DRAIN' in result.stdout and 'RELEASE hold' in result.stdout
    assert 'WAIT' not in result.stdout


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


@pytest.mark.parametrize(('owner', 'message'), [
    ('own', 'CORSIA is running on :9999 but not answering'),
    ('foreign', 'in use by a process that is not answering CORSIA'),
])
def test_status_identifies_unhealthy_process_owner(tmp_path: Path, owner: str, message: str):
    checkout = fake_checkout(tmp_path / 'checkout')
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    for name, script in {
        'curl': 'exit 22',
        'ps': "printf 'python\\n'",
        'lsof': '''case "$*" in
            *"-d cwd"*) printf 'n%s\\n' "$PID_CWD" ;;
            *) printf '4242\\n' ;;
        esac''',
    }.items():
        executable = bin_dir / name
        executable.write_text('#!/bin/sh\n' + script + '\n')
        executable.chmod(0o755)
    foreign = tmp_path / 'foreign'
    foreign.mkdir()
    env = {**os.environ, 'PATH': f'{bin_dir}:/usr/bin:/bin', 'HOME': str(tmp_path),
           'CORSIA_WORKSPACE': str(tmp_path / 'workspace'), 'CORSIA_STATE_DIR': str(tmp_path / 'state'),
           'CORSIA_TEST_MODE': '1', 'CORSIA_ANALYTICS_DISABLE': '1', 'BACKEND_PORT': '9999',
           'PID_CWD': str(checkout / 'backend' if owner == 'own' else foreign)}
    result = subprocess.run(['bash', str(checkout / 'scripts/corsia'), 'status'], env=env,
                            text=True, capture_output=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert message in result.stdout


@pytest.mark.parametrize(('code', 'message'), [(0, 'CORSIA backend :'), (7, 'CORSIA backend not running'), (28, 'health check on :9999 timed out')])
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
