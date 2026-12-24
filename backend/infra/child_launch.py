"""Start child processes without stopping the server while the operating system launches them.

uvloop launches a child on the event loop, between ``PyOS_BeforeFork`` and ``PyOS_AfterFork_Parent``.
On free-threaded Python that pair stops every thread, so a program that is slow to start (its file
is on a disk that is not answering) freezes the whole server, database workers included.

``install`` gives the application loop a ``subprocess_exec`` that launches on a thread with
``subprocess.Popen``, which stops no other thread. ``asyncio.create_subprocess_exec`` asks the running
loop to launch, so every caller is covered and gets the same ``asyncio.subprocess.Process`` as before.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
from asyncio.base_subprocess import BaseSubprocessTransport
from collections.abc import Callable
from typing import Any


class _Child:
    """One child and the thread that launches it, then waits for it to exit."""

    def __init__(self, loop: asyncio.AbstractEventLoop, argv: list, options: dict[str, Any]) -> None:
        self.loop = loop
        self.launched: asyncio.Future[subprocess.Popen] = loop.create_future()
        self.exited: asyncio.Future[int] = loop.create_future()
        # A daemon, so a child that outlives the server does not hold up the server's exit.
        threading.Thread(target=self._run, args=(argv, options), name="child-process", daemon=True).start()

    def _run(self, argv: list, options: dict[str, Any]) -> None:
        try:
            popen = subprocess.Popen(argv, **options)
        except BaseException as error:  # handed to the caller, whatever it is
            self._on_loop(self.launched.set_exception, error)
            return
        self._on_loop(self.launched.set_result, popen)
        _wait_for_exit(popen)
        if not self._on_loop(self._reap, popen):
            popen.wait()

    def _on_loop(self, call: Callable[..., Any], *args: Any) -> bool:
        try:
            self.loop.call_soon_threadsafe(call, *args)
        except RuntimeError:  # the loop closed first, so nobody is left to tell
            return False
        return True

    def _reap(self, popen: subprocess.Popen) -> None:
        """Collect the exit status on the loop, so a signal sent from the loop never meets a reused pid."""
        self.exited.set_result(popen.wait())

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
            popen.kill()
            for pipe in (popen.stdin, popen.stdout, popen.stderr):
                if pipe is not None:
                    pipe.close()
        raise cancelled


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
        child.exited.add_done_callback(lambda _exited: self._record_exit())

    def _start(self, *_args: Any, **options: Any) -> None:
        self._proc = options["popen"]

    def _record_exit(self) -> None:
        if self._returncode is None:
            self._process_exited(self._child.exited.result())

    async def _wait(self) -> int:
        # Python 3.11 answers only once the pipes are closed too, which a grandchild can delay.
        code = await asyncio.shield(self._child.exited)
        self._record_exit()  # a caller can wake before the callback above has run
        return code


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
        transport.close()
        await transport._wait()
        raise
    return transport, protocol


def install(loop: asyncio.AbstractEventLoop) -> None:
    """Make ``loop`` launch children off the loop; called once by ``lifespan`` at startup."""
    loop.subprocess_exec = _subprocess_exec  # type: ignore[method-assign]
