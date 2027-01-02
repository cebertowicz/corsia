"""Process-group liveness probing."""

from __future__ import annotations

import os

import psutil

from infra.process_start import start_time


def current_control_plane_pids() -> frozenset[int]:
    protected = {0, 1, os.getpid()}
    current = os.getpid()
    seen: set[int] = set()
    while current > 1 and current not in seen:
        seen.add(current)
        protected.add(current)
        try:
            current = psutil.Process(current).ppid()
        except psutil.Error:
            break
    return frozenset(protected)


def is_zombie(process: psutil.Process) -> bool:
    try:
        return process.status() in {
            psutil.STATUS_ZOMBIE,
            getattr(psutil, "STATUS_DEAD", "dead"),
            "terminated",
        }
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return True


def group_pids(pgid: int, *, ignore_zombie_leader: bool = False) -> tuple[int, ...]:
    if pgid <= 1:
        return ()
    # Exact process-group existence does not require broad host enumeration.
    # This is both a tighter ownership proof and works in the protected
    # envelope where macOS denies the sysctl used by ``psutil.pids()``.
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return ()
    except PermissionError:
        return live_group_members_after_eperm(pgid, ignore_zombie_leader=ignore_zombie_leader)
    return (pgid,)


def group_member_births(pgid: int) -> dict[int, float]:
    """Start time of each readable member of the group, keyed by pid, on a scale a system clock
    change doesn't move.

    A member that exits mid-read or can't be read is left out, and a refused
    enumeration gives an empty answer: a caller can only prove less from it.
    """
    births: dict[int, float] = {}
    try:
        pids = psutil.pids()
    except (psutil.Error, OSError, SystemError):
        return births
    for pid in pids:
        try:
            if pid > 1 and os.getpgid(pid) == pgid:
                births[pid] = start_time(psutil.Process(pid))
        except (psutil.Error, OSError, SystemError):
            continue
    return births


def holds_recorded_member(pgid: int, births: dict[int, float]) -> bool:
    """Whether a member recorded earlier, the leader included, is still in the group.

    ``stop_orphan_group`` sends SIGTERM only when the caller's check answers True.
    If the group outlives the 2-second grace, SIGKILL needs True again, or None (the
    check can't tell) and this proof. False never signals.

    A leader can exit on SIGTERM while a helper lives on, and then nothing about
    the leader can be checked (#2504). The kernel does not reuse a group id while
    the group has a member, so one recorded member still in it proves this is the
    same group.
    """
    for pid, birth in births.items():
        try:
            if os.getpgid(pid) == pgid and start_time(psutil.Process(pid)) == birth:
                return True
        except (psutil.Error, OSError, SystemError):
            continue
    return False


def live_group_members_after_eperm(pgid: int, *, ignore_zombie_leader: bool = False) -> tuple[int, ...]:
    """Resolve an EPERM group probe by looking for a non-zombie member.

    macOS answers EPERM, not success, for ``killpg(pgid, 0)`` when every
    remaining member is an unreaped zombie, so EPERM alone does not prove a
    live member. An unreaped zombie leader still counts as present: its owner
    reaps it, and the stop path settles the group only after that reap. For
    orphan recovery there is no child handle to reap, so its caller can instead
    check for any live member while ignoring the unreaped zombie leader.

    Any member whose state cannot be read, or an enumeration the envelope
    denies, keeps the conservative answer that the group still exists.
    """
    try:
        if not ignore_zombie_leader and psutil.Process(pgid).status() == psutil.STATUS_ZOMBIE:
            return (pgid,)
    except psutil.NoSuchProcess:
        pass
    except (psutil.Error, OSError, SystemError):
        return (pgid,)
    try:
        candidates = tuple(psutil.process_iter(["pid"]))
    except (psutil.Error, OSError, SystemError):
        return (pgid,)
    for candidate in candidates:
        try:
            if os.getpgid(candidate.pid) != pgid:
                continue
            if candidate.status() not in {
                psutil.STATUS_ZOMBIE,
                getattr(psutil, "STATUS_DEAD", "dead"),
                "terminated",
            }:
                return (pgid,)
        except (ProcessLookupError, psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
        except (PermissionError, psutil.AccessDenied, OSError, SystemError):
            return (pgid,)
    return ()
