"""End what is left of a browser whose close could not be confirmed, then let its thread start a fresh one.

Runs under the runtime's command_lock while the failed runtime is still the thread's session, so no new
runtime can be admitted for that thread until it finishes. It stops only processes CORSIA recorded for this
one session: Chrome through the handle it spawned, the agent-browser daemon through the identity recorded at
launch. The verdict comes from reads made after the stop. A part that can't be confirmed gone is left alone
and named in the log; the record is dropped either way, so the thread's next browser action starts fresh.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from dataclasses import replace
from functools import partial
from typing import Any

import psutil

from host_access import browser_identity as identity, browser_session_launch as launch

logger = logging.getLogger(__name__)
REAPED = "the browser stopped responding, so CORSIA closed it. Run the browser command again; a fresh browser starts"
# A leftover is never claimed closed: what can't be confirmed gone is left running, and a Chrome left on the
# saved profile makes the next saved-profile launch refuse with the profile-in-use text, so no fresh start is promised.
LEFT_RUNNING = ("the browser stopped responding, and CORSIA could not confirm all of it closed. Run the browser "
                "command again; a fresh browser starts once nothing is left holding its profile")
# Off macOS agent-browser starts Chrome itself and CORSIA holds no handle to it, so it can't be confirmed gone.
SERVER_STARTS_CHROME = sys.platform == "darwin"


def _daemon_birth(binding: Any) -> float | None:
    """The daemon's start time when the recorded process still runs, None when it is gone."""
    try:
        if identity.is_zombie(binding.pid):
            return None
        birth = identity.process_start_time(identity.process_for_identity(binding.pid))
    except identity.BrowserPidAbsent:
        return None
    if identity.creation_fingerprint_material(binding.pid, birth) != binding.birth:
        return None  # The pid was reused: the recorded daemon is gone.
    return birth


def _still_recorded(binding: Any, birth: float, socket_dir: Any, session: str) -> bool | None:
    """True only while the pid is the daemon recorded at launch: same birth, owner, group, executable and session
    environment, the identity launch bound. None for anything else, so nothing else is ever sent SIGTERM;
    ``group_probe.holds_recorded_member`` says when SIGKILL follows."""
    try:
        process = identity.process_for_identity(binding.pid)
        if (not process.is_running() or identity.process_start_time(process) != birth
                or process.uids().real != os.getuid() or os.getpgid(binding.pid) != binding.pid):
            return None
        if identity.executable_fingerprint_for_process(process)[1] != binding.executable:
            return None
        return True if identity.daemon_environment_matches(process, session=session, socket_dir=socket_dir) else None
    except (psutil.Error, OSError, identity.BrowserIdentityError, identity.BrowserPidAbsent):
        return None


def _daemon_gone(binding: Any, socket_dir: Any, session: str) -> bool:
    """Stop the recorded daemon if it still runs; report whether reads afterwards find it gone."""
    from host_access.processes import stop_orphan_group
    try:
        birth = _daemon_birth(binding)
        if birth is None:
            return True
        stop_orphan_group(binding.pid, partial(_still_recorded, binding, birth, socket_dir, session),
                          ignore_zombie_leader=True)
        return _daemon_birth(binding) is None
    except (psutil.Error, OSError, identity.BrowserIdentityError):
        return False


def _claimed_elsewhere(owner: Any, runtime: Any) -> bool:
    """Whether another session's record names the same daemon pid; such a pid is never signalled from here."""
    pid = runtime.record.binding.pid
    return any(other is not runtime and other.record.binding is not None and other.record.binding.pid == pid
               for other in owner._sessions.values())


def _client_ran(attempt: Any) -> bool:
    """Whether an agent-browser client may have started a daemon; an unknown attempt counts as started."""
    return attempt is not None and not attempt.rejected_before_daemon()


def _pid_gone(socket_dir: Any, session: str, *, client_ran: bool) -> bool:
    """With no recorded identity the only gone test is an absent pid; nothing is stopped."""
    try:
        raw, _ = identity.read_regular_sidecar(identity.session_sidecar_path(socket_dir, session, "pid"), 64)
        identity.process_for_identity(identity.parse_pid_sidecar(raw))
    except identity.BrowserPidAbsent:
        return True
    except identity.BrowserExitTornRead:
        # No pid file: gone only if no daemon was ever started and none of its files are there. Once a
        # client ran, a detached daemon can still write them later, so absence now is not proof.
        try:
            return not client_ran and identity.session_absent(socket_dir, session)
        except identity.BrowserIdentityError:
            return False
    except (psutil.Error, OSError, identity.BrowserIdentityError):
        return False
    return False


async def reap(owner: Any, runtime: Any) -> bool:
    """Stop the session's recorded leftovers and drop its record; True when both parts are confirmed gone."""
    record = runtime.record
    session = record.session
    if identity.SESSION_RE.fullmatch(session) is None or record.binding is not None and _claimed_elsewhere(owner, runtime):
        daemon_gone = False
    elif record.binding is not None:
        daemon_gone = await asyncio.to_thread(_daemon_gone, record.binding, owner.socket_dir, session)
    else:
        daemon_gone = await asyncio.to_thread(_pid_gone, owner.socket_dir, session,
                                              client_ran=_client_ran(runtime.attempt))
    chrome_seen = runtime.chrome is not None or SERVER_STARTS_CHROME
    chrome_closed = await launch.close_after_failure(runtime) is None
    if not chrome_closed:
        runtime.chrome = None  # Left for the person or the next start; never signalled again from here.
    chrome_gone = chrome_closed and chrome_seen
    runtime.leftover = not (daemon_gone and chrome_gone)
    if runtime.leftover:
        logger.warning("browser leftover not confirmed gone after a failed close: daemon=%s chrome=%s",
                       "gone" if daemon_gone else "left",
                       "gone" if chrome_gone else "left" if chrome_seen else "unseen")
    else:
        logger.info("browser leftover stopped after a failed close")
    from host_access.browser_session_commands import end_session
    await end_session(record.thread_id, session)  # A command's failure skipped the close that runs these hooks.
    await owner._remove_runtime(runtime)
    return not runtime.leftover


def reaped_message(runtime: Any) -> str:
    """What the agent is told after a reap: closed only when every part was confirmed gone."""
    return LEFT_RUNNING if runtime.leftover else REAPED


def close_message(runtime: Any) -> str:
    """browser_close's answer; a reap, before or inside the close, may have left part of it running."""
    return "Browser session ended; CORSIA could not confirm all of it closed." if runtime.leftover else "Browser session closed."


async def reap_unverified(owner: Any, runtime: Any) -> bool:
    """Before the thread's next browser action, stop what a failed close left; True when there was one to stop."""
    if runtime.record.terminal_state != "death_unverified":
        return False
    async with runtime.command_lock:
        if owner._sessions.get(runtime.record.thread_id) is runtime and runtime.record.terminal_state == "death_unverified":
            await reap(owner, runtime)
    return True


def _exited(binding: Any) -> bool:
    """Whether the recorded daemon is gone; one that can't be read counts as still there."""
    try:
        return _daemon_birth(binding) is None
    except (psutil.Error, OSError, identity.BrowserIdentityError):
        return False


async def _reap_finished(owner: Any, runtime: Any) -> bool:
    """Drop a session whose daemon acknowledged its close, took longer than the close waited, and has since exited.

    One still exiting is left as it is: its files go one by one, so only its process is read (#2351).
    """
    if (runtime.record.terminal_state != "resetting" or not runtime.close_acknowledged
            or not await asyncio.to_thread(_exited, runtime.record.binding)):
        return False
    async with runtime.command_lock:
        if owner._sessions.get(runtime.record.thread_id) is runtime and runtime.record.terminal_state == "resetting":
            from host_access.browser_session_commands import SESSION_RESTARTED
            owner._restart_notices[runtime.record.thread_id] = SESSION_RESTARTED
            await reap(owner, runtime)
    return True


async def reap_ended(owner: Any, runtime: Any) -> bool:
    """Drop a session whose close failed, or finished late, so a fresh browser can start; True when there was one."""
    return await reap_unverified(owner, runtime) or await _reap_finished(owner, runtime)


async def free_profile(owner: Any, profile: str | None) -> None:
    """Before a new session is given ``profile``: drop a holder that finished its close late, or the new one starts as
    a copy of a browser that is gone."""
    for holder in tuple(owner._sessions.values()):
        if profile is not None and holder.record.profile == profile:
            await _reap_finished(owner, holder)


def _waits_to_copy(owner: Any, runtime: Any) -> bool:
    return bool(runtime.record.copy_of and launch.not_started(runtime) and owner._sessions.get(runtime.record.thread_id) is runtime)


async def _choose_again(owner: Any, runtime: Any) -> None:
    """A command refused before its browser started leaves a session waiting to copy one that may have gone since:
    decide again, as for a new session, whether it opens on the saved profile itself."""
    if not _waits_to_copy(owner, runtime):
        return
    profile = runtime.record.site_profile
    await free_profile(owner, profile)
    async with owner._owner_lock:
        if _waits_to_copy(owner, runtime):  # Another command of this thread may have decided meanwhile.
            shared, copy_of = launch.assign(owner._sessions, profile, runtime.record.thread_id)
            launch.drop_copy(runtime.record)
            runtime.record = replace(runtime.record, profile=shared, copy_of=copy_of)


async def admit(owner: Any, thread_id: str, **kwargs: Any) -> Any:
    """The thread's runtime for its next action: a fresh one when the old one's close failed or finished late."""
    runtime = await owner._admit(thread_id, **kwargs)
    if await reap_ended(owner, runtime):
        runtime = await owner._admit(thread_id, **kwargs)
    await _choose_again(owner, runtime)
    return runtime
