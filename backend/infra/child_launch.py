"""Start child processes without stopping the server while the operating system launches them.

uvloop launches a child on the event loop, between ``PyOS_BeforeFork`` and ``PyOS_AfterFork_Parent``.
On free-threaded Python that pair stops every thread, so a program that is slow to start (its file
is on a disk that is not answering) freezes the whole server, database workers included.

``install`` gives the application loop a ``subprocess_exec`` that launches on a thread with
``subprocess.Popen``, which stops no other thread. ``asyncio.create_subprocess_exec`` asks the running
loop to launch, so every caller is covered and gets the same ``asyncio.subprocess.Process`` as before.

One thing differs from uvloop's launch, as it does for any ``subprocess.Popen``: a signal the server
ignores, such as SIGHUP under ``nohup``, starts out ignored in the child too.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import subprocess
import threading
from asyncio.base_subprocess import BaseSubprocessTransport
from collections.abc import Callable
from typing import Any

import psutil

from infra.process_group import OwnedProcessGroup

log = logging.getLogger(__name__)


def _launch(argv: list, options: dict[str, Any]) -> subprocess.Popen:
    """Start the program. Its pipes are socket pairs, as uvloop makes them.

    uvloop closes the descriptor it was given, then lets go of a socket but closes any other file object
    again, by which time another thread may have opened something else under that number.
    """
    pairs = {name: socket.socketpair() for name in ("stdin", "stdout", "stderr") if options[name] == subprocess.PIPE}
    try:
        popen = subprocess.Popen(argv, **{**options, **{name: theirs for name, (_ours, theirs) in pairs.items()}})
    except BaseException:
        for ours, _theirs in pairs.values():
            ours.close()
        raise
    finally:
        for _ours, theirs in pairs.values():
            theirs.close()
    for name, (ours, _theirs) in pairs.items():
        setattr(popen, name, ours)
    return popen


class _Child:
    """One child and the thread that launches it, then waits for it to exit."""

    def __init__(self, loop: asyncio.AbstractEventLoop, argv: list, options: dict[str, Any]) -> None:
        self.loop = loop
        self.launched: asyncio.Future[subprocess.Popen] = loop.create_future()
        self.exited: asyncio.Future[int] = loop.create_future()
        self.transport: _LaunchedTransport | None = None
        # The program's own group, bound while the launch is still its id; None unless the launch led one.
        self.family: OwnedProcessGroup | None = None
        # A daemon, so a child that outlives the server does not hold up the server's exit.
        threading.Thread(target=self._run, args=(argv, options), name="child-process", daemon=True).start()

    def _run(self, argv: list, options: dict[str, Any]) -> None:
        try:
            popen = _launch(argv, options)
        except BaseException as error:  # handed to the caller, whatever it is
            self._on_loop(self.launched.set_exception, error)
            return
        self._own_group(popen, options)
        self._on_loop(self.launched.set_result, popen)
        _wait_for_exit(popen)
        if not self._on_loop(self._reap, popen):
            popen.wait()

    def _own_group(self, popen: subprocess.Popen, options: dict[str, Any]) -> None:
        """Bind the program's own process group here, while this launch is certainly its leader.

        Only a launch that asked for ``start_new_session`` leads a group of its own; any other launch
        shares the launcher's group, whose id must never be signalled. Binding now keeps a cancelled
        caller from ever signalling an id another process may have taken by the time it acts.
        """
        if os.name != "posix" or not options.get("start_new_session"):
            return
        try:
            self.family = OwnedProcessGroup(popen.pid)
        except Exception as error:  # a failed binding must never strand the launch; the single kill still applies
            log.warning("child_launch: could not bind the process group of pid %s: %r", popen.pid, error)
            self.family = None

    def _on_loop(self, call: Callable[..., Any], *args: Any) -> bool:
        try:
            self.loop.call_soon_threadsafe(call, *args)
        except RuntimeError:  # the loop closed first, so nobody is left to tell
            return False
        return True

    def _reap(self, popen: subprocess.Popen) -> None:
        """Collect the exit status and record it in one step on the loop.

        A caller on the loop that sees no return code can then signal the pid: it is still this child's.
        (macOS before Python 3.13 can only collect on the child's thread, a moment earlier.)
        """
        code = popen.wait()
        self.exited.set_result(code)
        if self.transport is not None:
            self.transport._process_exited(code)

    async def wait_launched(self) -> subprocess.Popen:
        """The started process. A cancelled caller still waits for the launch, then the child is killed.

        The caller closes the files it is handing over as soon as this returns or raises, so it must not
        return while the launch can still use them.
        """
        cancelled: asyncio.CancelledError | None = None
        while not self.launched.done():
            try:
                await asyncio.wait([self.launched])
            except asyncio.CancelledError as error:
                cancelled = error
        if cancelled is None:
            return self.launched.result()
        if self.launched.exception() is None:
            popen = self.launched.result()
            self._stop_started(popen)
            for pipe in (popen.stdin, popen.stdout, popen.stderr):
                if pipe is not None:
                    pipe.close()
        raise cancelled

    def _stop_started(self, popen: subprocess.Popen) -> None:
        """Kill the started program: its whole group where the launch led one, the process alone otherwise.

        A launch that led its own group kills the group, so a cancelled launch of it leaves nothing of
        the program running: the program's children die with it, and the binding taken at launch proves
        the id is still the leader's, so no other group is signalled. A launch that shared the launcher's
        group kills only the new process; that group is not this launch's to kill, and its children can
        be left. A group the system refuses, or one that no longer matches, falls back to killing the
        new process alone with the refusal logged: popen is this launch's own child, and killing it by
        pid does nothing once it has been collected.
        """
        if self.family is not None:
            try:
                self.family.send(signal.SIGKILL)
                return
            except (RuntimeError, OSError, psutil.Error) as error:
                log.warning("child_launch: the group kill of pid %s failed (%r); killing the process alone", popen.pid, error)
        popen.kill()


def _wait_for_exit(popen: subprocess.Popen) -> None:
    """Return once the child has exited, leaving it unreaped where the platform allows that."""
    if not hasattr(os, "waitid"):  # macOS before Python 3.13
        popen.wait()
        return
    try:
        while (seen := os.waitid(os.P_PID, popen.pid, os.WEXITED | os.WNOWAIT)) and seen.si_code == os.CLD_STOPPED:
            # macOS also reports a stopped child here; take that notice and keep waiting for the exit.
            os.waitid(os.P_PID, popen.pid, os.WSTOPPED | os.WNOHANG)
    except ChildProcessError:
        pass  # already reaped, for example by the transport's close()


class _LaunchedTransport(BaseSubprocessTransport):
    """asyncio's own subprocess transport around a process that is already running."""

    def __init__(self, loop, protocol, argv, stdin, stdout, stderr, *, waiter, child: _Child, popen) -> None:
        self._child = child
        super().__init__(loop, protocol, argv, False, stdin, stdout, stderr, 0, waiter=waiter, popen=popen)
        child.transport = self
        if child.exited.done():  # it finished before this transport existed
            self._process_exited(child.exited.result())

    def _start(self, *_args: Any, **options: Any) -> None:
        self._proc = options["popen"]

    def _check_proc(self) -> None:
        super()._check_proc()
        if self._returncode is not None:  # asyncio's own says nothing; uvloop's raised, and callers catch it
            raise ProcessLookupError()

    async def _wait(self) -> int:
        # Python 3.11 answers only once the pipes are closed too, which a grandchild can delay.
        return await asyncio.shield(self._child.exited)


async def _subprocess_exec(
    protocol_factory, program, *args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options,
):
    """``loop.subprocess_exec``, launching on the child's own thread."""
    loop = asyncio.get_running_loop()
    argv = [program, *args]
    child = _Child(loop, argv, {"stdin": stdin, "stdout": stdout, "stderr": stderr, "bufsize": 0, **options})
    popen = await child.wait_launched()
    protocol, waiter = protocol_factory(), loop.create_future()
    transport = _LaunchedTransport(
        loop, protocol, argv, stdin, stdout, stderr, waiter=waiter, child=child, popen=popen,
    )
    try:
        await waiter
    except BaseException:
        # A cancel here lands while the pipes are connected; transport.close() would kill only the
        # leader, so stop the program the same way wait_launched does. Also when the leader has already
        # exited: what it started can still be running in its group (#4909).
        child._stop_started(popen)
        transport.close()
        await transport._wait()
        raise
    return transport, protocol


def install(loop: asyncio.AbstractEventLoop) -> None:
    """Make ``loop`` launch children off the loop; called once by ``lifespan`` at startup."""
    loop.subprocess_exec = _subprocess_exec  # type: ignore[method-assign]
