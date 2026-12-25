"""WebSocket ``presence`` frames and socket-close release.

A presence frame is state, not an input: it is handled inline by the frame
reader and never reaches the Turn queue, message admission, or any wake.
Frames carry no client time; the server stamps every transition. Every
failure here is logged and dropped, because presence must never break the
socket or block a message.

Frames::

    {"type": "presence", "surface": "chat", "thread_id": "…", "state": "foreground",
     "focused": true}          # focused optional; on a claimed session it only toggles focus
    {"type": "presence", "surface": "chat", "thread_id": "…", "state": "background",
     "reason": "hidden"}        # reason optional; "hidden" starts the 30 s grace
    {"type": "presence", "surface": "chat", "thread_id": "…", "state": "idle",
     "idle_for_ms": 612000}
    {"type": "presence", "surface": "chat", "thread_id": "…",
     "state": "document_open_capability", "document_open": {"can_show": true,
     "visible_artifact_id": null}}
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from fastapi import WebSocket
from loguru import logger

from infra import presence, state, thread_updates, usage_summary
from infra.background_tasks import track_background_task
from infra.database import get_db
from infra.db_async import run_in_db, run_read
from infra.time import utc_now
from infra.ws_session import session_id

MAX_IDLE_FOR = timedelta(days=1)
SWEEP_INTERVAL_SECONDS = 30



def _parse_document_open_capability(data: dict) -> tuple[bool, str | None] | None:
    """Validate a memory-only delivery capability frame without changing presence."""
    document_open = data.get("document_open")
    if data.get("state") != "document_open_capability" or not isinstance(document_open, dict):
        return None
    can_show, visible_artifact_id = document_open.get("can_show"), document_open.get("visible_artifact_id")
    if not isinstance(can_show, bool) or (visible_artifact_id is not None and not isinstance(visible_artifact_id, str)):
        return None
    return can_show, visible_artifact_id


def _parse_release(data: dict) -> tuple[str, timedelta | None] | None:
    """Return the (reason, idle_for) a background or idle frame asks for."""
    if data.get("state") == "background":
        return ("hidden" if data.get("reason") == "hidden" else "navigated", None)
    idle_ms = data.get("idle_for_ms")
    if data.get("state") != "idle" or isinstance(idle_ms, bool) or not isinstance(idle_ms, int):
        return None
    return ("idle", min(timedelta(milliseconds=max(0, idle_ms)), MAX_IDLE_FOR))


def _run(fn, **kwargs):
    db = get_db()
    try:
        return fn(db, now=utc_now(), **kwargs)
    finally:
        db.close()


async def _apply(fn, **kwargs) -> None:
    """Run one record writer, then nudge each changed thread's update dot.

    The nudge follows the writer's commit on the event loop, where sockets
    live; a thread whose write failed is never nudged, so its dot stays on.
    """
    changed = await run_in_db(_run, fn, **kwargs) or []
    by_user: dict[str, list[str]] = {}
    for user_id, thread_id in changed:
        by_user.setdefault(user_id, []).append(thread_id)
    for user_id, thread_ids in by_user.items():
        thread_updates.notify_changed(user_id, list(dict.fromkeys(thread_ids)))


def _keep_visible_artifact(thread_id: str, user_id: str, artifact_id: str) -> dict | None:
    from infra.auth import may_access_artifact
    from infra.queries import get_thread_for_user
    from registry import models
    from registry.keep_store import keep_artifact

    db = get_db()
    try:
        if get_thread_for_user(thread_id, user_id, db=db) is None:
            return None
        artifact = models.get_artifact(artifact_id, db=db)
        if artifact is None or not may_access_artifact(artifact["parent_thread_id"], user_id, db=db):
            return None
        if not keep_artifact(artifact_id, kind="shown", by_id=None, source="pane_open", db=db):
            return None
        return artifact
    finally:
        db.close()


async def handle_presence(ws: WebSocket, user: dict, data: dict, *, owned_thread_fn) -> None:
    """Apply one presence frame from ``ws``; never raises."""
    thread_id = data.get("thread_id")
    surface = data.get("surface")
    if (not isinstance(thread_id, str) or not thread_id
            or surface not in presence.ACCEPTED_SURFACES):
        logger.debug(f"presence: ignored malformed frame {data!r}")
        return
    try:
        capability = _parse_document_open_capability(data)
        if data.get("state") == "document_open_capability":
            if capability is None:
                logger.debug(f"presence: ignored malformed frame {data!r}")
                return
            changed = presence.update_document_open_capability(
                user_id=user["id"], thread_id=thread_id, session=session_id(ws),
                can_show=capability[0], visible_artifact_id=capability[1],
            )
            if changed and capability[1]:
                artifact = await run_in_db(_keep_visible_artifact, thread_id, user["id"], capability[1])
                if artifact is not None:
                    from registry.service import notify_changed

                    await run_read(notify_changed, artifact)
            return
        if data.get("state") == "foreground":
            focused = data.get("focused") if isinstance(data.get("focused"), bool) else None
            if focused is not None and presence.is_claimed(
                    session=session_id(ws), surface=surface, thread_id=thread_id):
                await _apply(presence.set_focus, session=session_id(ws),
                             surface=surface, focused=focused)
                return
            if await owned_thread_fn(user, thread_id) is None:
                await state.send_to_client(ws, {
                    "type": "error", "thread_id": thread_id,
                    "message": "not_authorized_for_thread",
                })
                return
            await _apply(presence.claim, user_id=user["id"], surface=surface,
                         thread_id=thread_id, session=session_id(ws), focused=focused)
            return
        parsed = _parse_release(data)
        if parsed is None:
            logger.debug(f"presence: ignored malformed frame {data!r}")
            return
        reason, idle_for = parsed
        await _apply(presence.release, session=session_id(ws),
                     surface=surface, reason=reason, idle_for=idle_for)
    except Exception as exc:
        logger.warning(f"presence: frame for {thread_id} dropped: {exc}")


async def _release_socket(session: str) -> None:
    try:
        await _apply(presence.release_session, session=session)
    except Exception as exc:
        logger.warning(f"presence: release of closed socket {session} failed: {exc}")


def release_socket(ws: WebSocket) -> None:
    """Release every claim of a closing socket, in the background."""
    try:
        task = asyncio.get_running_loop().create_task(
            _release_socket(session_id(ws)), name="presence_control:release_socket")
    except RuntimeError:
        return
    track_background_task(task)


async def presence_sweep_loop() -> None:
    """Reconcile the record after startup, then advance visit timers every 30 s."""
    try:
        await run_in_db(_run, presence.reconcile_startup)
    except Exception as exc:
        logger.warning(f"presence: startup reconcile failed: {exc}")
    while True:
        await asyncio.sleep(SWEEP_INTERVAL_SECONDS)
        try:
            await _apply(presence.sweep)
            await run_in_db(usage_summary.record_current_install_week)  # a recorded week is one read; this covers a week boundary
        except Exception as exc:
            logger.warning(f"presence: sweep failed: {exc}")
