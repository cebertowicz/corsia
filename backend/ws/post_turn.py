"""Post-turn work for threads served over the WebSocket.

Handles placeholder-title generation after a turn completes.
"""

from __future__ import annotations

import asyncio
from infra.time import utc_now_iso
from typing import Callable, Awaitable

from loguru import logger

from infra.background_tasks import track_background_task
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db
from infra.thread_title_constants import DEFAULT_THREAD_TITLE
from infra.thread_titles import retitle_thread, write_thread_title
from core.thread_history import generate_thread_title


async def ensure_thread_title(
    thread_id: str,
    ws_send: Callable[[dict], Awaitable[None]],
) -> None:
    """Generate a title if the thread still has the placeholder title.

    A thread with no selected model keeps its placeholder: the title is made on
    the thread's own model, and the post-turn call after the first turn on a
    newly selected model names it. A failed generation also keeps the
    placeholder, so the post-turn call after the next turn tries again.
    """
    try:
        def _load_context():
            db = get_db()
            thread_row = db.execute(
                "SELECT title, model, confinement FROM threads WHERE id = ?",
                (thread_id,),
            ).fetchone()
            recent = db.execute(
                "SELECT role, content FROM messages WHERE thread_id = ? "
                "AND delivery_state = 'delivered' "
                "AND role IN ('user', 'assistant') AND content IS NOT NULL "
                "ORDER BY created_at ASC LIMIT 8",
                (thread_id,),
            ).fetchall()
            db.close()
            return dict(thread_row) if thread_row else None, [dict(r) for r in recent]

        thread_row, recent = await run_in_db(_load_context)
        if thread_row is None or thread_row["confinement"] is not None:
            return
        current_title = thread_row.get("title") or DEFAULT_THREAD_TITLE
        if current_title and current_title != DEFAULT_THREAD_TITLE:
            return
        model = str((thread_row or {}).get("model") or "").strip()
        if not model:
            logger.info("Thread {} has no model yet; title deferred", thread_id)
            return

        title = await generate_thread_title(recent, model, thread_id=thread_id)
        if not title:
            logger.info("Thread {} has no generated title yet; retrying after its next turn", thread_id)
            return

        def _save_title():
            with write_transaction(None, scope="save_thread_title") as db:
                current = db.execute(
                    "SELECT * FROM threads WHERE id = ?",
                    (thread_id,),
                ).fetchone()
                current_title = current["title"] if current else DEFAULT_THREAD_TITLE
                if current is None or current["confinement"] is not None or (current_title and current_title != DEFAULT_THREAD_TITLE):
                    return False
                now = utc_now_iso()
                if current is not None and title != current_title:
                    retitle_thread(db, current, title, now)
                else:
                    write_thread_title(db, thread_id, title, now)
                return True

        saved = await run_in_db(_save_title)
        if saved:
            await ws_send({"type": "thread_updated", "thread_id": thread_id, "title": title})
    except Exception as e:
        logger.warning("Thread title generation failed: {}", e)


async def start_title_early(
    thread_id: str,
    user_id: str,
) -> None:
    """Start title generation immediately after the first message is accepted.

    Called before turn dispatch so long-running turns don't leave the thread
    titled "New Chat" until completion. Uses thread broadcast instead of a
    live ws_send so it works whether or not the originating socket is still open.

    The double-check inside ensure_thread_title prevents a duplicate DB write
    if the post-turn call also fires (it will see the title is already set).
    """
    from infra import state

    async def _broadcast(msg: dict) -> None:
        state.broadcast_event(thread_id, user_id, msg)

    await ensure_thread_title(thread_id, _broadcast)


async def run_post_turn_tasks(
    thread_id: str,
    content: str,
    ws_send: Callable[[dict], Awaitable[None]],
) -> None:
    """Replace a placeholder title after a turn completes successfully."""
    track_background_task(asyncio.create_task(
        ensure_thread_title(thread_id, ws_send), name="post_turn:ensure_thread_title"))
