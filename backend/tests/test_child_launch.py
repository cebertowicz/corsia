"""A child that is slow to start never stops the server (infra/child_launch.py)."""

from __future__ import annotations

import asyncio
import errno
import fcntl
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from asyncio.subprocess import PIPE

import pytest
import uvloop
from infra import child_launch

# Only a hang reaches this: a held child gives up by itself, so a stopped server cannot hang the run.
GIVE_UP = 20


def _on_server_loop(main) -> None:
    """Run ``main`` on the loop the server uses, with the launcher installed the way startup does."""

    async def body() -> None:
        child_launch.install(asyncio.get_running_loop())
        await main()

    with asyncio.Runner(loop_factory=uvloop.new_event_loop) as runner:
        runner.run(body())


class _HeldLaunch:
    """A launch that stops between fork and exec until ``release``, like a program on a disk not answering."""

    def __init__(self) -> None:
        self.began_read, self.began_write = os.pipe()
        self.go_read, self.go_write = os.pipe()

    def hold(self) -> None:
        """Runs in the child, before the program starts."""
        os.write(self.began_write, b"x")
        if not select.select([self.go_read], [], [], GIVE_UP)[0]:
            raise TimeoutError("the server could not run while this child was starting")

    async def begun(self) -> None:
        await asyncio.to_thread(os.read, self.began_read, 1)

    def release(self) -> None:
        os.write(self.go_write, b"x")

    def close(self) -> None:
        for end in (self.began_read, self.began_write, self.go_read, self.go_write):
            os.close(end)


@pytest.fixture
def held():
    launch = _HeldLaunch()
    yield launch
    launch.close()


def test_the_loop_and_other_threads_run_while_a_child_is_starting(held):
    async def main() -> None:
        launch = asyncio.create_task(asyncio.create_subprocess_exec("true", preexec_fn=held.hold))
        await held.begun()  # answered by another thread, then by the loop, with the child still starting
        assert not launch.done()
        held.release()
        assert await (await launch).wait() == 0

    _on_server_loop(main)


def test_a_caller_cancelled_during_the_launch_leaves_no_child(held):
    seen = []

    async def main() -> None:
        real = child_launch._Child.wait_launched

        async def wait_launched(self):
            seen.append(self)
            return await real(self)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(child_launch._Child, "wait_launched", wait_launched)
            launch = asyncio.create_task(asyncio.create_subprocess_exec("sleep", "600", preexec_fn=held.hold))
            await held.begun()
            launch.cancel()
            await asyncio.sleep(0)
            assert not launch.done()  # the launch still uses the caller's files
            held.release()
            with pytest.raises(asyncio.CancelledError):
                await launch
        assert await seen[0].exited == -signal.SIGKILL

    _on_server_loop(main)


def _lock_free(path: str) -> bool:
    """Whether no process holds an exclusive lock on the file; this test's lock holder holds one."""
    with open(path, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        fcntl.flock(handle, fcntl.LOCK_UN)
        return True


def _until(check, timeout: float = GIVE_UP) -> bool:
    """Poll ``check`` until it answers True, or give up and answer whatever it last said."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return check()


@pytest.mark.skipif(os.name != "posix", reason="a process group is a POSIX idea")
def test_a_cancelled_launch_that_led_its_own_group_kills_the_whole_program(tmp_path):
    """A cancelled launch leaves nothing of the program: the children it started die with it (#4909)."""
    lock, born = str(tmp_path / "lock"), str(tmp_path / "grandchild")
    holder = (
        f"import fcntl, os, sys, time; f = open({lock!r}, 'a');"
        f" fcntl.flock(f, fcntl.LOCK_EX); open({born!r}, 'w').write(str(os.getpid())); time.sleep(600)"
    )
    program = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {holder!r}]); time.sleep(600)"

    async def main() -> None:
        started, gate = threading.Event(), threading.Event()
        real = child_launch._launch

        def launch_then_hold(argv, options):
            popen = real(argv, options)
            started.set()  # the program runs now, and starts the lock holder of its own
            gate.wait(GIVE_UP)
            return popen

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(child_launch, "_launch", launch_then_hold)
            launch = asyncio.create_task(
                asyncio.create_subprocess_exec(sys.executable, "-c", program, start_new_session=True),
            )
            await asyncio.to_thread(started.wait)
            assert await asyncio.to_thread(_until, lambda: not _lock_free(lock)), (
                "the program never started its lock holder"
            )
            launch.cancel()
            gate.set()
            try:
                with pytest.raises(asyncio.CancelledError):
                    await launch
                # The holder died with the killed family, so the lock is free again.
                assert await asyncio.to_thread(_until, lambda: _lock_free(lock))
            finally:
                # Leave nothing behind, whether this run proved the fix or not.
                if not _lock_free(lock):
                    try:
                        os.kill(int(open(born).read()), signal.SIGKILL)
                    except (FileNotFoundError, ProcessLookupError, ValueError):
                        pass

    _on_server_loop(main)


@pytest.mark.skipif(os.name != "posix", reason="a process group is a POSIX idea")
@pytest.mark.parametrize("leader_exits", [False, True])
def test_a_cancelled_launch_past_its_launched_handoff_kills_the_whole_program(tmp_path, leader_exits):
    """A cancel one stage later, while the pipes are still being connected, kills the group too.

    That holds when the program itself has already exited and only what it started is left.
    """
    lock, born = str(tmp_path / "lock"), str(tmp_path / "grandchild")
    holder = (
        f"import fcntl, os, sys, time; f = open({lock!r}, 'a');"
        f" fcntl.flock(f, fcntl.LOCK_EX); open({born!r}, 'w').write(str(os.getpid())); time.sleep(600)"
    )
    program = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {holder!r}])"
    if not leader_exits:
        program += "; time.sleep(600)"

    async def main() -> None:
        gate, connected, children, pipes = threading.Event(), threading.Event(), [], []
        real_connect = child_launch._LaunchedTransport._connect_pipes

        async def connect_then_hold(self, waiter):
            children.append(self._child)
            pipes.extend((self._proc.stdin, self._proc.stdout, self._proc.stderr))
            connected.set()  # the transport exists and the task now waits on the pipe connection
            await asyncio.to_thread(gate.wait, GIVE_UP)
            await real_connect(self, waiter)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(child_launch._LaunchedTransport, "_connect_pipes", connect_then_hold)
            launch = asyncio.create_task(asyncio.create_subprocess_exec(
                sys.executable, "-c", program, stdin=PIPE, stdout=PIPE, stderr=PIPE, start_new_session=True,
            ))
            try:
                assert await asyncio.to_thread(connected.wait, GIVE_UP), "the transport was never built"
                assert await asyncio.to_thread(_until, lambda: not _lock_free(lock)), (
                    "the program never started its lock holder"
                )
                if leader_exits:
                    assert await asyncio.wait_for(asyncio.shield(children[0].exited), GIVE_UP) == 0
                await asyncio.sleep(0)  # one turn: the task now suspends on the held connection
                assert not launch.done()
                launch.cancel()
                gate.set()
                with pytest.raises(asyncio.CancelledError):
                    await launch
                # The holder died with the killed group, so the lock is free again and the pipes can close.
                assert await asyncio.to_thread(_until, lambda: _lock_free(lock))
                async with asyncio.timeout(GIVE_UP):
                    while any(pipe.fileno() != -1 for pipe in pipes):
                        await asyncio.sleep(0.05)
            finally:
                gate.set()
                # Leave nothing behind, whether this run proved the fix or not.
                if not _lock_free(lock):
                    try:
                        os.kill(int(open(born).read()), signal.SIGKILL)
                    except (FileNotFoundError, ProcessLookupError, ValueError):
                        pass

    _on_server_loop(main)


@pytest.mark.skipif(os.name != "posix", reason="a process group is a POSIX idea")
def test_a_cancelled_launch_without_its_own_group_signals_no_group(held):
    """A launch that shares the launcher's group kills only the new process, never that group (#4909)."""

    async def main() -> None:
        seen = []
        sibling = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        try:
            real = child_launch._Child.wait_launched

            async def wait_launched(self):
                seen.append(self)
                return await real(self)

            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(child_launch._Child, "wait_launched", wait_launched)
                launch = asyncio.create_task(asyncio.create_subprocess_exec("sleep", "600", preexec_fn=held.hold))
                await held.begun()
                launch.cancel()
                await asyncio.sleep(0)
                assert not launch.done()  # the launch still uses the caller's files
                held.release()
                with pytest.raises(asyncio.CancelledError):
                    await launch
            assert seen[0].family is None  # no group was bound: this launch shares the launcher's
            assert await seen[0].exited == -signal.SIGKILL  # the new process died
            assert sibling.poll() is None  # the launcher's group, this test's own included, lives on
        finally:
            sibling.kill()
            sibling.wait()

    _on_server_loop(main)


@pytest.mark.skipif(os.name != "posix", reason="a process group is a POSIX idea")
@pytest.mark.parametrize("error", [PermissionError(errno.EPERM, "killpg refused"), RuntimeError("group ownership changed")])
def test_a_group_kill_that_fails_still_kills_the_process_and_cancels(error):
    """A group kill that is refused or no longer matches still kills the new process, closes the pipes and raises the cancel."""

    async def main() -> None:
        seen = []

        class RefusingGroup:
            def __init__(self, pid: int) -> None:
                self.pid = pid

            def send(self, selected_signal: signal.Signals) -> None:
                raise error

        real = child_launch._Child.wait_launched

        async def wait_launched(self):
            seen.append(self)
            return await real(self)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(child_launch, "OwnedProcessGroup", RefusingGroup)
            patch.setattr(child_launch._Child, "wait_launched", wait_launched)
            launch = asyncio.create_task(asyncio.create_subprocess_exec(
                "sleep", "600", stdin=PIPE, stdout=PIPE, stderr=PIPE, start_new_session=True,
            ))
            try:
                await asyncio.sleep(0)  # let the launch start, or a cancel before its first step skips it whole
                assert seen, "the launch never reached the waiting caller"
                launch.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await launch
                child = seen[0]
                popen = child.launched.result()
                assert await child.exited == -signal.SIGKILL  # the single kill got the new process
                # The pipes are sockets; a closed socket answers -1 from fileno().
                assert all(pipe is not None and pipe.fileno() == -1 for pipe in (popen.stdin, popen.stdout, popen.stderr))
            finally:
                # A failing run must not leave the program running either.
                if seen and not seen[0].launched.exception():
                    proc = seen[0].launched.result()
                    if proc.returncode is None:
                        proc.kill()

    _on_server_loop(main)


@pytest.mark.skipif(os.name != "posix", reason="a process group is a POSIX idea")
def test_a_binding_that_fails_never_strands_the_launch():
    """Whatever the group binding does, the launch still hands the process to its caller."""

    async def main() -> None:
        seen = []
        real = child_launch._Child.wait_launched

        async def wait_launched(self):
            seen.append(self)
            return await real(self)

        class Unbindable:
            def __init__(self, pid: int) -> None:
                raise OSError(errno.EACCES, "the leader could not be read")

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(child_launch, "OwnedProcessGroup", Unbindable)
            patch.setattr(child_launch._Child, "wait_launched", wait_launched)
            # asyncio.wait, not wait_for: a launch whose future never completes cannot be cancelled
            # either — wait_launched waits for the launch by design — so the bound wait must fail.
            launch = asyncio.create_task(asyncio.create_subprocess_exec("true", start_new_session=True))
            try:
                done, _ = await asyncio.wait({launch}, timeout=10)
                assert done, "the launch never handed its process over"
                child = launch.result()
                assert await child.wait() == 0
            finally:
                # A failing run must not leave a launch the runner cannot shut down.
                for child in seen:
                    if not child.launched.done():
                        child.launched.set_exception(RuntimeError("the test is ending"))
                await asyncio.gather(launch, return_exceptions=True)

    _on_server_loop(main)


def test_a_child_talks_and_reports_its_exit_as_before():
    async def main() -> None:
        sent = b"x" * 1_000_000
        echo = await asyncio.create_subprocess_exec("cat", stdin=PIPE, stdout=PIPE, stderr=PIPE)
        assert await echo.communicate(sent) == (sent, b"")
        assert echo.returncode == 0

        with pytest.raises(FileNotFoundError):
            await asyncio.create_subprocess_exec("/no/such/program")

    _on_server_loop(main)


def test_each_pipe_is_a_socket_on_both_ends():
    """uvloop closes any other kind of file twice, and the second close can hit another thread's file."""

    async def main() -> None:
        kinds = "import os, stat; print([stat.S_ISSOCK(os.fstat(fd).st_mode) for fd in (0, 1, 2)])"
        child = await asyncio.create_subprocess_exec(sys.executable, "-c", kinds, stdin=PIPE, stdout=PIPE, stderr=PIPE)
        transport = child._transport  # type: ignore[attr-defined]
        ours = [transport.get_pipe_transport(fd).get_extra_info("pipe") for fd in (0, 1, 2)]
        assert all(isinstance(end, socket.socket) for end in ours)
        assert await child.communicate() == (b"[True, True, True]\n", b"")

    _on_server_loop(main)


def test_the_exit_code_is_there_as_soon_as_wait_answers(monkeypatch):
    async def main() -> None:
        exiting, reap, seen = asyncio.Event(), child_launch._Child._reap, []

        def reap_with_a_caller_already_waking(self, popen):
            # Both run ahead of whatever the exit itself queues.
            asyncio.get_running_loop().call_soon(lambda: seen.append(child.returncode))
            exiting.set()
            reap(self, popen)

        monkeypatch.setattr(child_launch._Child, "_reap", reap_with_a_caller_already_waking)
        child = await asyncio.create_subprocess_exec("sh", "-c", "read line; exit 7", stdin=PIPE)
        assert child.stdin is not None
        child.stdin.write(b"\n")
        await exiting.wait()
        assert await child.wait() == 7
        assert child.returncode == 7
        assert seen == [7]  # never a pid that is collected but still looks alive

    _on_server_loop(main)


def test_a_stopped_child_is_not_taken_for_a_finished_one():
    async def main() -> None:
        child = await asyncio.create_subprocess_exec("cat", stdin=PIPE, stdout=PIPE)
        child.send_signal(signal.SIGSTOP)
        await asyncio.sleep(0.2)  # long enough for the waiting thread to be told of the stop
        assert child.returncode is None
        child.send_signal(signal.SIGCONT)
        assert await child.communicate(b"still here") == (b"still here", None)
        assert child.returncode == 0

    _on_server_loop(main)


def test_an_exit_is_reported_while_a_grandchild_still_holds_the_pipe():
    async def main() -> None:
        child = await asyncio.create_subprocess_exec("sh", "-c", "sleep 600 & echo $!; exit 7", stdout=PIPE)
        assert child.stdout is not None
        grandchild = int(await child.stdout.readline())
        try:
            assert await child.wait() == 7
            assert not child.stdout.at_eof()
            with pytest.raises(ProcessLookupError):
                child.kill()
        finally:
            os.kill(grandchild, signal.SIGKILL)

    _on_server_loop(main)
