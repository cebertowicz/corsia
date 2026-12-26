"""Bound cleanup for the app-server process family owned by one session."""

from __future__ import annotations

import asyncio
import logging
import signal

import psutil

from infra.process_group import OwnedProcessGroup


def family_exited(session) -> bool:
    """Whether the session's app-server and all its children are confirmed gone."""
    group = getattr(session, "_process_group", None)
    if group is None or session.returncode is None:
        return False
    try:
        return not group._alive()
    except (RuntimeError, OSError, psutil.Error):
        return False


def signal_process(proc, group: OwnedProcessGroup | None, *, force: bool) -> None:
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
