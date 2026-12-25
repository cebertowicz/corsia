"""A bound, identity-checked handle on one private POSIX process group.

The group is bound while the launching process is certainly its leader, so a caller can signal the
whole group later without re-deriving the id: the binding proves the id still belongs to the same
process, and POSIX reserves a group's id while any member of it is alive.
"""

from __future__ import annotations

import asyncio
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


class OwnedProcessGroup:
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
                raise RuntimeError("process group ownership changed")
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
