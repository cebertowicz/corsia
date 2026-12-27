"""AF_UNIX producer proof on a permitted runner; bind failures are never skipped."""
import asyncio
import stat

import pytest
from host_access import browser_identity as identity, browser_sessions as sessions, processes
from tests.browser_process_fixture import synthetic_browser, DAEMON, EXIT_TIMEOUT  # noqa: F401

pytestmark = pytest.mark.integration
SOCKET_DAEMON = DAEMON.replace(
    'paths[2].touch()  # Explicit endpoint transport seam under protected execution.',
    'sock = socket.socket(socket.AF_UNIX)\nsock.bind(str(paths[2])); sock.listen()',
).replace(
    'for line in sys.stdin:',
    "stream, _ = sock.accept()\nfor line in stream.makefile('r'):",
).replace(
    "    print(json.dumps({'id': request['id'], 'success': True, 'data': {'closed': True}}), flush=True)",
    "    stream.sendall((json.dumps({'id': request['id'], 'success': True, 'data': {'closed': True}}) + '\\n').encode())",
)


async def test_actual_socket_slow_ack_and_kernel_peer_identity(synthetic_browser, monkeypatch):
    fake = synthetic_browser
    monkeypatch.setattr(identity, 'socket_artifact_mode', stat.S_ISSOCK)
    fake.real_socket = True
    fake.code = SOCKET_DAEMON
    fake.env_changes = {'TEST_CLOSE_DELAY': '0.3', 'TEST_CHILD': '1', 'TEST_HOLD_EXIT': '1'}
    fake.owner.close_timeout = 0.05
    await fake.owner.run('thread', ['snapshot'])
    runtime = fake.owner._sessions['thread']
    record = runtime.record
    stamp = identity.artifact_stamp(fake.owner.socket_dir / f'{record.session}.sock', socket_file=True)
    await asyncio.sleep(1.15)
    await fake.owner.run('thread', ['snapshot'])
    assert identity.artifact_stamp(fake.owner.socket_dir / f'{record.session}.sock', socket_file=True) == stamp
    with pytest.raises(sessions.BrowserSessionCleanupError, match='pending'):
        await fake.owner.close_thread('thread')
    pending = runtime.close_task
    assert fake.children[record.session].poll() is None
    await asyncio.wait_for(asyncio.shield(pending), EXIT_TIMEOUT)
    fake.release_exit(record.session)
    await asyncio.to_thread(fake.children[record.session].wait, EXIT_TIMEOUT)
    await fake.owner.close_thread('thread')
    assert fake.owner.live_count() == 0
    assert identity.session_absent(fake.owner.socket_dir, record.session)
    fake.env_changes = {}
    fake.owner.close_timeout = EXIT_TIMEOUT
    await fake.owner.run('thread', ['snapshot'])
    await fake.owner.shutdown()
    await fake.owner.shutdown()


async def test_actual_connected_foreign_peer_rejected(synthetic_browser, monkeypatch, caplog):
    fake = synthetic_browser
    monkeypatch.setattr(identity, 'socket_artifact_mode', stat.S_ISSOCK)
    fake.real_socket = True
    fake.code = SOCKET_DAEMON
    await fake.owner.run('thread', ['snapshot'])
    await fake.owner.run('foreign', ['snapshot'])
    foreign = fake.owner._sessions['foreign'].record

    async def wrong_endpoint(path, **kwargs):
        return await fake.socket_connect(str(fake.owner.socket_dir / f'{foreign.session}.sock'), **kwargs)

    monkeypatch.setattr(asyncio, 'open_unix_connection', wrong_endpoint)
    own = fake.owner._sessions['thread'].record
    signalled = []
    stop = processes.stop_orphan_group

    def recording_stop(pid, *args, **kwargs):
        signalled.append(pid)
        return stop(pid, *args, **kwargs)
    monkeypatch.setattr(processes, 'stop_orphan_group', recording_stop)
    # The close reaches a peer that isn't this session's daemon, so it is refused and never certified. What the
    # thread left is then stopped through its own recorded identity only; the foreign session is never signalled.
    assert await fake.owner.close_thread('thread') == 'Browser session closed.'
    assert 'thread' not in fake.owner._sessions and fake.owner.live_count() == 1
    assert foreign.binding.pid not in signalled and set(signalled) <= {own.binding.pid}
    assert fake.owner._sessions['foreign'].record is foreign
    # The refusal still leaves one warning, type name only: it can be the only sign another peer answered.
    refused = [r for r in caplog.records if r.levelname == 'WARNING' and 'BrowserIdentityChanged' in r.getMessage()]
    assert len(refused) == 1 and 'peer identity changed' not in caplog.text
    # EOF can end the one-connection test daemon on its own (exit 0); it is never signalled.
    assert (fake.children[foreign.session].poll() or 0) >= 0
