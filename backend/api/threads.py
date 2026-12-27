"""Thread list, creation, and system-message endpoints.

Message routes live in thread_messages.py.
Thread metadata, model-selection, and deletion routes are in thread_mutations.py.
Runtime-state routes (KV-cache warm, active-turn snapshot) are in
thread_runtime.py.
"""

from __future__ import annotations

import json
import uuid
from functools import partial
from infra.time import utc_now_iso

from fastapi import APIRouter, HTTPException

from api.locality_refusal import agent_locality_refused_response
from infra.auth import authenticate_async
from infra.chat_comment_answers import strip_answer_tags
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db, run_read
from infra.packed_rows import fetch_all
from infra.sidebar_preview import LAST_MESSAGE_PREVIEW
from infra.product_events import emit_product_event
from infra.conductor import get_all_coordination_ids
from infra.corsia_agent import get_corsia_agent
from infra.fresh_threads import create_visible_fresh_thread
from infra.local_only import LocalityRefused, add_local_only_payload_fields, require_startable_model
from infra.queries import (
    get_thread_for_user,
    insert_message,
    thread_available_sql,
    thread_is_explicitly_archived,
)

router = APIRouter(prefix="/api", tags=["threads"])

#: Thread columns the chat list does not carry: turn, model-switch, compaction, confinement and
#: local-only engine state that no caller of this route reads. An unread column still costs its
#: name once per listed thread. The frontend keeps each row as its `Thread`
#: (frontend/src/lib/stores/threads.ts), which declares none of these; thread detail and the
#: routes that own each value (model switch, local-only, roster) still serve them. Any other
#: `threads` column reaches the list unless it is named here.
_LIST_INTERNAL_COLUMNS = (
    "agent_roster_updated_at",
    "confinement",
    "confined_read_dirs",
    "execution_epoch",
    "history_epoch",
    "last_auto_retry_at",
    "last_context_change_seq",
    "local_only_cut_seq",
    "next_input_order",
    "next_message_seq",
    "pending_compaction_detail",
    "pending_compaction_trigger",
    "pending_execution_epoch",
    "switch_actor_id",
    "switch_actor_kind",
    "switch_after_input_order",
    "switch_checkpoint_choice",
    "switch_reason",
    "switch_requested_at",
)

#: The listed fields that nobody writes words in. An agent outside a chat's project gets only these
#: as they are, so a column added later is withheld from it until it is named here.
_LIST_FACTS = frozenset({
    "agent_enabled", "agent_status", "archived_at", "archived_reason", "created_at", "dormant_at", "id",
    "lifecycle_state", "local_only", "model", "parent_thread_id", "pending_model", "pinned", "profile", "project_id",
    "purged_at", "reasoning_effort", "runtime_context_epoch", "spawned_by", "switch_operation_id", "switch_status",
    "updated_at", "user_id",
})


@router.get("/threads")
async def list_threads(token: str, archived: int = 0):
    """Return visible chat threads for the authenticated user."""
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)
    def _query():
        db = get_db()
        conductor_ids = get_all_coordination_ids(db=db)
        # Sidebar visibility = parent presence (single source of truth):
        # ``spawned_by IS NULL`` ⇒ top-level/visible. By design ``spawned_by`` is
        # set ONLY for hidden subagents — every visible-peer spawn path leaves it
        # NULL: delegation create_thread sets it solely for thread_kind=subagent
        # (and rejects parentless subagents, #539); create_child_thread always
        # sets it, because every child it creates is a hidden subagent.
        # AP2 forbids re-introducing a semantic classification column that
        # could resurrect the old divergence.
        from infra.project_fence import HistoryFence, withhold
        from infra.thread_confinement import Reader, hidden_clause, project_thread

        reader = Reader.from_user(user)
        fence = HistoryFence.for_list(reader, db=db)
        visible, identity = hidden_clause(reader, "s")
        sql = f"""SELECT s.*,
               CASE WHEN {visible} THEN {LAST_MESSAGE_PREVIEW} END as last_message
               FROM threads s WHERE s.user_id = ?
               AND {thread_available_sql('s', include_explicit_archives=bool(archived))}
               AND s.spawned_by IS NULL"""
        params: list = [*identity, user["id"]]
        if conductor_ids:
            placeholders = ','.join('?' * len(conductor_ids))
            sql += f" AND (s.id NOT IN ({placeholders}) OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = s.project_id AND p.status = 'archived'))"
            params.extend(conductor_ids)
        sql += " ORDER BY s.updated_at DESC"
        try:
            rows = fetch_all(db, sql, params)
            agent_id = get_corsia_agent(db=db) if conductor_ids else None
            projected = []
            coordination = []
            for row in rows:
                item = fence.without_words(project_thread(reader, row), "switch_error", "last_message")
                for column in _LIST_INTERNAL_COLUMNS:
                    item.pop(column, None)
                # A chat with a cut keeps its title, as search_history shows it, and what its agent is for.
                item = withhold(item, fence.withheld_line(item["project_id"]), *item.keys() - _LIST_FACTS)
                item['last_message'] = strip_answer_tags(item['last_message'])
                item['archived'] = 1 if thread_is_explicitly_archived(row) else 0
                if row['id'] in conductor_ids:
                    item['coordination'] = 'corsia' if row['id'] == agent_id else 'conductor'
                    coordination.append(item)
                else:
                    projected.append(item)
            add_local_only_payload_fields([*projected, *coordination], db=db)
            if fence.any_walled:  # the chat that keeps one of these local may be in another project
                kept = [item for item in (*projected, *coordination) if item["local_only_inherited_from_thread_id"]]
                homes = dict(db.execute(
                    "SELECT id, project_id FROM threads WHERE id IN (SELECT value FROM json_each(?))",
                    (json.dumps([item["local_only_inherited_from_thread_id"] for item in kept]),),
                ).fetchall()) if kept else {}
                for item in kept:
                    line = fence.withheld_line(homes.get(item["local_only_inherited_from_thread_id"]))
                    item.update(withhold(item, line, "local_only_inherited_from_title"))
            return projected, coordination
        finally:
            db.close()

    threads, coordination = await run_read(_query)
    from connections.harness_refresh import schedule_refresh_for_selections

    schedule_refresh_for_selections(thread.get("model") for thread in threads)
    return {"threads": threads, "coordination": coordination}


@router.post("/threads")
async def create_thread(token: str, body: dict):
    """Create a visible fresh chat thread."""
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)
    now = utc_now_iso()
    project_id = body.get("project_id") or None
    caller = user.get("thread_id")  # the agent calling through its API tool; a person's sign-in has none
    from connections.harness_refresh import prepare_selection

    try:
        if caller:
            await run_in_db(partial(require_startable_model, body.get("model"), project_id=project_id,
                                    started_by=(caller,)))
        await prepare_selection(body.get("model"))
        thread_row = await create_visible_fresh_thread(
            user_id=user["id"],
            profile=body.get("profile", "personal"),
            title=body.get("title", "New Chat"),
            model=body.get("model"),
            project_id=project_id,
            reasoning_effort=body.get("reasoning_effort") or None,
            created_at=now, account_id=body.get("account_id"), actor_thread_id=caller,
        )
    except LocalityRefused as exc:
        return agent_locality_refused_response(exc)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    thread_id = thread_row["id"]
    emit_product_event(
        "thread", "started",
        thread_id=thread_id, user_id=user["id"],
        properties={"project_id": project_id},
    )
    return {"thread_id": thread_id}


@router.post("/threads/{thread_id}/system-message")
async def add_system_message(thread_id: str, token: str, body: dict):
    """Insert a system message (e.g. model switch log) into a thread."""
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)
    content = body.get("content", "")
    if not content:
        raise HTTPException(400, "content required")
    msg_id = str(uuid.uuid4())
    now = utc_now_iso()

    def _insert():
        with write_transaction(None, scope="add_system_message") as db:
            thread_row = get_thread_for_user(thread_id, user["id"], db=db)
            if not thread_row:
                return False
            insert_message(
                thread_id, "system", content, None,
                msg_id=msg_id, db=db, created_at=now,
            )
            return True

    found = await run_in_db(_insert)
    if not found:
        raise HTTPException(404)
    return {"ok": True, "message_id": msg_id}
