"""Codex retirement and shutdown: end one thread's local Codex state and its thread artifacts."""

from __future__ import annotations

import asyncio
import logging

from infra.background_tasks import track_background_task
from infra.db_async import run_in_db, run_in_db_unless_owned
from infra.database import write_transaction
from core.turn_core import TurnTerminalResult
from subagents.codex_process import family_exited
from subagents.codex_shutdown_error import record_and_broadcast_shutdown_marker
from subagents.codex_runtime_state import _APP_SESSIONS, _CODEX_THREADS, _DEAD, _LIVE, _LiveCodex
from subagents.codex_runtime_support import (
    _SET_ASIDE_SESSIONS, async_method as _async_method, terminate_app_session as _terminate_app_session,
)
from subagents.codex_runtime_broadcast import _default_broadcast
from subagents.codex_turn_settlement import (
    _DYNAMIC_TOOL_DRAIN_TIMEOUT_S, _finish_interrupted_turn, _finish_transport_exit,
)
from subagents.codex_live_fence import (
    _finish_fenced_live, _quiesce_tool_turn, _terminate_exact_live,
)

log = logging.getLogger(__name__)


def _retire_registered_thread_artifacts(
    thread_id: str, db=None, *, keep_thread_id: str | None = None,
    held_lock: asyncio.Lock | None = None,
) -> bool:
    """Archive the thread's active Codex registrations.

    A caller whose job can outlive its transition lock passes that lock. Once Stop
    abandons it, a newer turn may have started its own provider thread, so only the
    provider threads first registered before that moment are archived.
    """
    from registry import models

    with write_transaction(db, scope="retire_codex_thread_artifacts") as _db:
        # Read inside the write: a newer turn registers only after the lock is abandoned.
        abandoned_at = None if held_lock is None else _LIVE.abandoned_at(held_lock)
        # CROSS JOIN fixes the join order: this thread's registrations, never every Codex identity.
        rows = _db.execute(
            """SELECT i.id,i.external_id
               FROM artifact_registrations r
               CROSS JOIN artifact_identities i ON i.id=r.artifact_id
               WHERE r.parent_thread_id=? AND i.integration='codex'
                 AND i.type='thread' AND i.state='active'
                 AND r.relationship_state IN ('owner-pinned', 'owner-active')
                 AND (? IS NULL OR i.external_id<>?)
                 AND (? IS NULL OR r.created_at<?)""",
            (thread_id, keep_thread_id, keep_thread_id, abandoned_at, abandoned_at),
        ).fetchall()
        for row in rows:
            models.retire(row["id"], db=_db)
        return bool(rows)


def _retiring_provider_thread(thread_id: str, live: _LiveCodex | None) -> str | None:
    return _CODEX_THREADS.get(thread_id) or getattr(live, "codex_thread_id", None)


def _drop_provider_thread(thread_id: str, retiring: str | None, held_lock: asyncio.Lock) -> bool:
    """Forget the in-memory provider thread id; once Stop abandons the lock, only the retiring one."""
    if _LIVE.holds(thread_id, held_lock) or _CODEX_THREADS.get(thread_id) == retiring:
        return _CODEX_THREADS.pop(thread_id, None) is not None
    return False


async def _stop_stored_session(thread_id: str, owned: object | None, held_lock: asyncio.Lock) -> bool:
    """Stop the stored idle session; once Stop abandons the lock, only the one this retirement owned."""
    def newer_turns() -> bool:
        return _APP_SESSIONS.get(thread_id) is not owned and not _LIVE.holds(thread_id, held_lock)

    # Asked again afterwards: a newer turn can store its session while the owned one is stopping.
    return newer_turns() or await _terminate_app_session(thread_id) or newer_turns()


async def _retire_locked(
    thread_id: str,
    *,
    held_lock: asyncio.Lock,
    db=None,
    broadcast=None,
    keep_resume_handle: bool = False,
) -> bool:
    """Retire local state, optionally preserving the durable provider thread."""
    _LIVE.require_held(thread_id, held_lock)
    changed = False
    live = _LIVE.get(thread_id)
    live_session = getattr(live, "session", None)
    owned = _APP_SESSIONS.get(thread_id) if live is None else live_session
    retiring = _retiring_provider_thread(thread_id, live)
    bcast = broadcast or _default_broadcast
    drain_result = (
        await _quiesce_tool_turn(thread_id, live, bcast, db=db)
        if live is not None
        else None
    )
    if drain_result is False:
        return False
    if live is not None and drain_result is True:
        if not await _finish_fenced_live(
            thread_id,
            live,
            "retire_requested",
            bcast,
            db=db,
        ):
            return False
    if live is not None and drain_result is None:
        identity = live.corsia_turn
        if identity is not None:
            await _finish_interrupted_turn(
                thread_id,
                live,
                "retire_requested",
                bcast,
                db,
                create_marker=False,
            )
        live.provider_context_untrusted = True
    app_session = _APP_SESSIONS.get(thread_id)
    if app_session is not None:
        changed = True
        if app_session is not live_session:
            if not await _stop_stored_session(thread_id, owned, held_lock):
                return False
    if live is not None:
        changed = True
        if drain_result is not True:
            from subagents.lifecycle import terminate_and_pop

            await terminate_and_pop(
                thread_id,
                live_registry=_LIVE,
                extra_pops=[_CODEX_THREADS, _APP_SESSIONS],
            )
    if not keep_resume_handle:
        changed = _drop_provider_thread(thread_id, retiring, held_lock) or changed
        changed = await run_in_db_unless_owned(
            db, _retire_registered_thread_artifacts, thread_id, db=db, held_lock=held_lock,
        ) or changed
    return changed


async def _retire_missing_rollout(thread_id: str, live: _LiveCodex, *, db, held_lock: asyncio.Lock) -> None:
    """Forget a provider thread that Codex can no longer resume, and its artifacts."""
    _drop_provider_thread(thread_id, live.codex_thread_id, held_lock)
    try:
        await run_in_db_unless_owned(
            db, _retire_registered_thread_artifacts, thread_id, db=db, held_lock=held_lock,
        )
    finally:
        # A handle lookup during the job can restore the old id; keep a newer turn's id.
        if _CODEX_THREADS.get(thread_id) == live.codex_thread_id:
            _CODEX_THREADS.pop(thread_id, None)


async def _mark_dead_locked(thread_id: str, *, broadcast=None) -> None:
    """Permanently retire one Codex continuation under its transition lock."""
    live = _LIVE.get(thread_id)
    bcast = broadcast or _default_broadcast
    drain_result = (
        await _quiesce_tool_turn(thread_id, live, bcast) if live is not None else None
    )
    if drain_result is False:
        return
    if live is not None and drain_result is True:
        if not await _finish_fenced_live(
            thread_id,
            live,
            "mark_dead_requested",
            bcast,
        ):
            return
        _DEAD.add(thread_id)
        _CODEX_THREADS.pop(thread_id, None)
        await run_in_db(_retire_registered_thread_artifacts, thread_id)
        return

    _DEAD.add(thread_id)
    if live is not None:
        identity = live.corsia_turn
        if identity is not None:
            await _finish_interrupted_turn(
                thread_id,
                live,
                "mark_dead_requested",
                bcast,
                create_marker=False,
            )
        live.provider_context_untrusted = True
    if not await _terminate_app_session(thread_id):
        return
    from subagents.lifecycle import terminate_and_pop

    await terminate_and_pop(
        thread_id,
        live_registry=_LIVE,
        dead_set=_DEAD,
        extra_pops=[_CODEX_THREADS, _APP_SESSIONS],
    )
    await run_in_db(_retire_registered_thread_artifacts, thread_id)


async def _force_shutdown_unsettled_app_server(
    thread_id: str,
    live: _LiveCodex,
    bcast,
) -> None:
    """Kill one fenced app-server reader, then settle its durable tool debt."""
    session = live.session
    current = _LIVE.get(thread_id)
    if current is not None and current is not live:
        raise RuntimeError(
            f"Codex live owner changed before forced shutdown: {thread_id}"
        )
    if _APP_SESSIONS.get(thread_id) is not session:
        raise RuntimeError(
            f"Codex app-server owner changed before forced shutdown: {thread_id}"
        )
    revoke = getattr(session, "revoke_dynamic_tool_admission", None)
    wait_requests_idle = _async_method(
        session,
        "wait_dynamic_tool_requests_idle",
    )
    terminate = _async_method(session, "terminate")
    if not callable(revoke) or wait_requests_idle is None or terminate is None:
        raise RuntimeError(
            f"Codex app-server cannot force-stop exact reader: {thread_id}"
        )
    revoke()
    live.provider_context_untrusted = True
    await terminate()
    await asyncio.wait_for(
        wait_requests_idle(),
        timeout=_DYNAMIC_TOOL_DRAIN_TIMEOUT_S,
    )
    current = _LIVE.get(thread_id)
    if current is not None and current is not live:
        raise RuntimeError(
            f"Codex live owner changed during forced shutdown: {thread_id}"
        )
    code = getattr(session, "returncode", None)
    await _finish_transport_exit(
        thread_id,
        live,
        session,
        code,
        "Codex app-server was force-terminated during backend shutdown after "
        "its dynamic tool did not settle.",
        bcast,
    )


async def _shutdown_live_owner(
    thread_id: str,
    live: _LiveCodex,
    bcast,
) -> None:
    from subagents.lifecycle import terminate_and_pop

    turn_id = getattr(live.corsia_turn, "turn_id", None)
    drain_result = await _quiesce_tool_turn(thread_id, live, bcast)
    if _LIVE.get(thread_id) is not live:
        return
    if drain_result is False:
        if _APP_SESSIONS.get(thread_id) is not live.session:
            raise RuntimeError(f"Codex app-server tool settlement failed: {thread_id}")
        await _force_shutdown_unsettled_app_server(thread_id, live, bcast)
        return
    terminal = await _finish_interrupted_turn(
        thread_id,
        live,
        "backend_shutdown",
        bcast,
        create_marker=False,
    )
    if _LIVE.get(thread_id) is not live:
        return
    if drain_result is True:
        cleaned = await _terminate_exact_live(thread_id, live)
    else:
        cleaned = await terminate_and_pop(
            thread_id,
            live_registry=_LIVE,
            extra_pops=[_APP_SESSIONS, _CODEX_THREADS],
        )
    if not cleaned:
        raise RuntimeError(f"Codex exact live survived shutdown: {thread_id}")
    if terminal is TurnTerminalResult.APPLIED:
        await record_and_broadcast_shutdown_marker(thread_id, turn_id)


async def _shutdown_idle_app_owner(thread_id: str) -> None:
    if await _terminate_app_session(thread_id):
        _CODEX_THREADS.pop(thread_id, None)
        return
    raise RuntimeError(f"{thread_id}: idle app-server session survived shutdown")


def stop_abandoned_session(thread_id: str, session) -> None:
    """Stop, in the background, an app-server that Stop gave up on; it stays tracked until that succeeds."""
    if family_exited(session):
        return
    _SET_ASIDE_SESSIONS[id(session)] = (thread_id, session)
    track_background_task(asyncio.create_task(_stop_set_aside_session(session)))


async def _stop_set_aside_session(session) -> None:
    await session.terminate()
    # A session still starting has no process yet: terminate() returns, and start() has yet to kill it.
    if family_exited(session):
        _SET_ASIDE_SESSIONS.pop(id(session), None)


async def _shutdown_set_aside_sessions(
    failures: list[str], pending_cancel: asyncio.CancelledError | None,
) -> asyncio.CancelledError | None:
    """Stop each set-aside app-server again; add the survivors to failures and return the first cancel."""
    for key, (thread_id, session) in list(_SET_ASIDE_SESSIONS.items()):
        try:
            await session.terminate()
        except asyncio.CancelledError as exc:
            pending_cancel = pending_cancel or exc
            log.warning("codex_runtime: stopping a set-aside app-server of %s was cancelled; still tracked", thread_id)
        except Exception as exc:  # noqa: BLE001 — an unconfirmed exit stays tracked and is reported
            log.error("codex_runtime: a set-aside app-server of %s survived shutdown: %s", thread_id, exc)
            failures.append(f"{thread_id}: a set-aside app-server survived shutdown: {exc}")
        else:
            _SET_ASIDE_SESSIONS.pop(key, None)
    return pending_cancel
