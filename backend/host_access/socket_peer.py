"""Which owned process is on the other end of a unix socket CORSIA serves.

A socket that hands out a saved value answers only a descendant of the one running process it serves:
the spawned command or script and anything it starts, such as the ``corsia`` client inside ``"$(…)"``,
even after a ``setsid()`` (Linux bubblewrap's ``--new-session`` gives the client a new session and
group). The peer's pid comes from the kernel (macOS ``LOCAL_PEERPID``, Linux ``SO_PEERCRED``) at connect
time; its parent chain is then read up to ``_MAX_DEPTH`` steps. A peer that can't be read, has exited, was
reparented away from the served process, or sits deeper than that is not served.
"""

from __future__ import annotations

import socket
import struct
import sys
from typing import Any, Callable

import psutil

from host_access.processes import PROCESS_OWNER, ProcessRecord

#: macOS <sys/un.h>: SOL_LOCAL is 0 and LOCAL_PEERPID is 2; Python's socket module doesn't name them.
_SOL_LOCAL = 0
_LOCAL_PEERPID = 2
_PEERCRED = struct.Struct("3i")
#: Parent steps read before refusing; a command's tree of shells, sandbox and client is a handful deep.
_MAX_DEPTH = 64

#: Called with the accepted socket; True only for a peer the socket may serve.
PeerCheck = Callable[[Any], bool]


def peer_pid(sock: Any) -> int | None:
    """The connecting process's pid, or None when the kernel can't say."""
    try:
        if sys.platform == "darwin":
            pid = struct.unpack("i", sock.getsockopt(_SOL_LOCAL, _LOCAL_PEERPID, 4))[0]
        elif sys.platform.startswith("linux"):
            pid = _PEERCRED.unpack(sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _PEERCRED.size))[0]
        else:
            return None
    except (OSError, struct.error):
        return None
    return pid if pid > 0 else None


def descends_from(pid: int, roots: set[int]) -> bool:
    """True only when ``pid`` or one of its first ``_MAX_DEPTH`` ancestors is in ``roots``; any read error refuses."""
    if not roots:
        return False
    try:
        process: psutil.Process | None = psutil.Process(pid)
        for _ in range(_MAX_DEPTH):
            if process is None:
                return False
            if process.pid in roots:
                return True
            # parent() checks the parent's start time, so a reused pid doesn't count as the parent.
            process = process.parent()
    except psutil.Error:
        return False
    return False


def in_owned_tree(match: Callable[[ProcessRecord], bool]) -> PeerCheck:
    """A check that passes only for a descendant of a running owned process that ``match`` picks."""

    def check(sock: Any) -> bool:
        pid = peer_pid(sock)
        if pid is None:
            return False
        return descends_from(pid, {record.pid for record in PROCESS_OWNER.running_records() if match(record)})

    return check


def in_command(permit_id: str) -> PeerCheck:
    """The host command spawned under this consumed permit."""
    return in_owned_tree(lambda record: record.permit_id == permit_id)


def in_script_run(thread_id: str, run_id: str) -> PeerCheck:
    """The script run the process owner spawned for this thread and run."""
    turn_id = f"script:{run_id}"
    return in_owned_tree(lambda record: record.thread_id == thread_id and record.turn_id == turn_id)
