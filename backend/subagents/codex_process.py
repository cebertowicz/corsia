"""Bound cleanup for the app-server process family owned by one session."""

from __future__ import annotations

import asyncio
import logging
import os
import signal

import psutil


def _identified(pid: int) -> psutil.Process:
    """The process with this ID; raises if its start time can't be read.

    Compare two with ==: that ignores changes to the system clock, and create_time() does not.
    """
    process = psutil.Process(pid)
    process.create_time()
    return process


class CodexProcessGroup:
    """A private POSIX group; never signal a reused leader or a released group."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.released = False
        self.killed = False
        try:
            self._leader: psutil.Process | None = _identified(pid)
        except psutil.NoSuchProcess:
            # A fast launcher can exit before binding; any later occupant is another process.
            self._leader = None

    def _assert_binding(self) -> None:
        """Release the group if another process has its ID; raise if the leader no longer leads it."""
        try:
            if _identified(self.pid) != self._leader:
                # POSIX reserves a group's ID until its last member is gone, so the group is gone.
                self.released = True
                return
            if os.getpgid(self.pid) != self.pid or os.getsid(self.pid) != self.pid:
                raise RuntimeError("Codex process group ownership changed")
        except (psutil.NoSuchProcess, ProcessLookupError):
            # POSIX retains this group ID while its original children remain.
            pass

    def send(self, selected_signal: signal.Signals) -> None:
        # A delivered SIGKILL is final; Darwin denies re-signalling the zombies.
        if self.released or self.killed:
            return
        self._assert_binding()
        if self.released:
            return
        try:
            os.killpg(self.pid, selected_signal)
        except ProcessLookupError:
            self.released = True
            return
        self.killed = selected_signal == signal.SIGKILL

    def _alive(self) -> bool:
        if self.released:
            return False
        self._assert_binding()
        if self.released:
            return False
        # Query only the group we created; protected hosts can deny global
        # process enumeration. Permission denial is not proof of cleanup.
        try:
            os.killpg(self.pid, 0)
            return True
        except PermissionError:
            return True  # Still present or unverifiable; retain the deadline.
        except ProcessLookupError:
            pass
        self.released = True
        return False

    async def wait(self, timeout: float) -> None:
        async with asyncio.timeout(timeout):
            while self._alive():
                await asyncio.sleep(.02)


def family_exited(session) -> bool:
    """Whether the session's app-server and all its children are confirmed gone."""
    group = getattr(session, "_process_group", None)
    if group is None or session.returncode is None:
        return False
    try:
        return not group._alive()
    except (RuntimeError, OSError, psutil.Error):
        return False


def signal_process(proc, group: CodexProcessGroup | None, *, force: bool) -> None:
    if group is not None:
        group.send(signal.SIGKILL if force else signal.SIGTERM)
    elif proc is not None and proc.returncode is None:
        try:
            if force:
                proc.kill()
            else:
                proc.terminate()
        except ProcessLookupError:
            pass


async def cancel_reader_bounded(session, timeout: float, log: logging.Logger) -> None:
    reader = session._reader
    if reader is None or reader is asyncio.current_task():
        return
    caller = asyncio.current_task()
    if session._tool_requests is not None and caller is not None:
        # Cutover cannot join itself; external Stop still drains all tools.
        session._tool_requests.tasks.discard(caller)
    for _attempt in range(2):
        if reader.done():
            break
        reader.cancel()
        done, _ = await asyncio.wait({reader}, timeout=timeout)
        if done:
            break
    if not reader.done():
        raise RuntimeError("codex app-server reader resisted bounded cancellation")
    try:
        reader.result()
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        log.warning("codex_app_server: reader stopped with error: %s", exc)
