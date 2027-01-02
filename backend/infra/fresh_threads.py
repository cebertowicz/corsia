"""Fresh CORSIA thread creation helpers.

This is intentionally narrow: it creates new CORSIA thread rows and shapes the
visibility payload for clients. It does not attach provider sessions, fork
history, split ranges, dispatch sends, or reconstruct transcripts.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from loguru import logger

from core.project_context import resolve_project_paths
from infra.config import WORKSPACE
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db
from infra.execution_class import provider_label
from infra.local_only import inherited_cause, names_ready_models, require_local_only_model
from infra.queries import insert_message
from infra.send_broadcast import broadcast_message_rows


_THREAD_EVENT_FIELDS = (
    "id",
    "user_id",
    "profile",
    "title",
    "model",
    "project_id",
    "parent_thread_id",
    "spawned_by",
    "local_only",
    "reasoning_effort",
    "created_at",
    "updated_at",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _field(row: Any, key: str) -> Any:
    if hasattr(row, "keys") and key in row.keys():
        return row[key]
    if isinstance(row, dict):
        return row.get(key)
    return None


def thread_payload(row: Any) -> dict:
    """Return the stable client-visible thread shape for creation events."""
    return {key: _field(row, key) for key in _THREAD_EVENT_FIELDS}



class SpawnVisibilityRejected(ValueError):
    """Raised when a spawned thread cannot be linked to its parent safely."""


def _ensure_project_exists(db, project_id: str | None) -> None:
    if not project_id:
        return
    if not db.execute("SELECT id FROM projects WHERE id = ?", (project_id,)).fetchone():
        raise ValueError(f"Project not found: {project_id}")


def _refuse_outside_local_only_project(db, spawned_by: str | None, project_id: str | None) -> None:
    """A worker may start in a Local only project only under a parent that is in that project.

    Otherwise its report back to the outside parent would reach a cloud-bound thread unheld.
    Chats carry no ``spawned_by`` and are not refused: their sends are held instead.
    """
    from llm.locality import project_cloud_models_off

    if not spawned_by or not project_id or not project_cloud_models_off(project_id, db=db):
        return
    parent = db.execute("SELECT project_id FROM threads WHERE id = ?", (spawned_by,)).fetchone()
    if parent is not None and (parent["project_id"] or None) != project_id:
        raise SpawnVisibilityRejected(
            "project_id: a worker can't start inside a Local only project its parent is not in"
        )


def _check_spawner(db, spawned_by: str | None, user_id: str, actor_thread_id: str | None) -> None:
    """A subagent's parent is the thread that creates it, owned by the same user."""
    if not spawned_by:
        return
    if actor_thread_id and spawned_by != actor_thread_id:
        raise SpawnVisibilityRejected(
            "a subagent's parent is the thread that creates it; leave the parent out. "
            "To have another agent run a worker, ask that agent."
        )
    if not db.execute(
        "SELECT id FROM threads WHERE id = ? AND user_id = ?", (spawned_by, user_id),
    ).fetchone():
        raise SpawnVisibilityRejected(
            "spawned_by: thread not found or not owned by the authenticated user"
        )


def create_fresh_thread(
    *,
    user_id: str,
    thread_id: str | None = None,
    profile: str | None = None,
    title: str = "New Chat",
    model: str | None = None,
    project_id: str | None = None,
    spawned_by: str | None = None,
    parent_thread_id: str | None = None,
    created_at: str | None = None,
    reasoning_effort: str | None = None,
    account_id: str | None = None,
    actor_thread_id: str | None = None,
    db=None,
) -> dict:
    """Insert a new threads row and return its visibility payload.

    Callers pass only creation-time facts they already own. The selected
    ``model`` stays the routing truth for provider dispatch. ``spawned_by`` is
    the single source of truth for subagent-ness: set it (to the parent's id)
    for a spawned worker; leave it ``None`` for a top-level thread.
    """
    sid = thread_id or str(uuid.uuid4())[:8]
    now = created_at or _now()
    with write_transaction(db, scope="create_fresh_thread") as _db:
        _ensure_project_exists(_db, project_id)
        _refuse_outside_local_only_project(_db, spawned_by, project_id)
        # Preserve thread restrictions and carry project policy across project boundaries.
        cause = inherited_cause((spawned_by, parent_thread_id, actor_thread_id), project_id=project_id, db=_db)
        require_local_only_model(
            model,
            thread_local_only=cause == "thread_local_only",
            cloud_off=cause == "project_cloud_off",
            db=_db,
            spawn=True,
            thread_id=actor_thread_id or spawned_by or parent_thread_id,
        )
        row = {
            "id": sid,
            "user_id": user_id,
            "profile": profile,
            "title": title,
            "model": model,
            "project_id": project_id,
            "parent_thread_id": parent_thread_id,
            "spawned_by": spawned_by,
            "local_only": int(cause is not None),
            "reasoning_effort": reasoning_effort,
            "created_at": now,
            "updated_at": now,
        }
        values = {key: value for key, value in row.items() if value is not None}
        cols = list(values.keys())
        marks = ", ".join("?" for _ in cols)
        _db.execute(
            f"INSERT INTO threads ({', '.join(cols)}, last_context_change_seq) "
            f"VALUES ({marks}, "
            "(SELECT COALESCE(MAX(seq), 0) FROM context_change_journal))",
            tuple(values[col] for col in cols),
        )
        from connections.account_selection import bind_model_account

        bind_model_account(sid, model, account_id=account_id,
                           actor_thread_id=actor_thread_id or spawned_by, db=_db)
    return thread_payload(row)


def emit_thread_created(thread: dict) -> None:
    """Publish the fresh-thread visibility contract for WebSocket clients."""
    from infra import state

    try:
        state.broadcast_to_user(
            thread["user_id"],
            {"type": "thread_created", "thread": thread_payload(thread)},
        )
    except Exception as exc:
        logger.warning(f"fresh-thread visibility broadcast failed: {exc}")


async def create_visible_fresh_thread(
    *,
    user_id: str,
    thread_id: str | None = None,
    profile: str | None = None,
    title: str = "New Chat",
    model: str | None = None,
    project_id: str | None = None,
    spawned_by: str | None = None,
    parent_thread_id: str | None = None,
    created_at: str | None = None,
    reasoning_effort: str | None = None,
    thread_kind: str | None = None,
    emit_spawn_chip: bool = False,
    account_id: str | None = None,
    actor_thread_id: str | None = None,
    confined_read_dirs: tuple[str, ...] = (),
) -> dict:
    """Create a fresh visible thread and publish its visibility side effects.

    Non-empty ``confined_read_dirs`` makes it an ``untrusted`` worker in the same
    write (``infra.thread_confinement``), outside any host-access lineage.

    This is the shared fresh-create/spawn primitive. It preserves the selected
    ``model`` as dispatch truth and only writes the existing ``spawned_by`` +
    ``subagent_ref`` linkage when a caller is actually creating a spawned
    worker.
    """

    @names_ready_models
    def _create() -> dict:
        with write_transaction(None, scope="create_visible_fresh_thread") as db:
            _check_spawner(db, spawned_by, user_id, actor_thread_id)
            created = create_fresh_thread(
                user_id=user_id,
                thread_id=thread_id,
                profile=profile,
                title=title,
                model=model,
                project_id=project_id,
                spawned_by=spawned_by,
                parent_thread_id=parent_thread_id,
                created_at=created_at,
                reasoning_effort=reasoning_effort,
                account_id=account_id,
                actor_thread_id=actor_thread_id,
                db=db,
            )
            if confined_read_dirs:
                from infra import thread_confinement
                from subagents.cc_invocation import CONFINEMENT_UNTRUSTED

                thread_confinement.record(db, created["id"], CONFINEMENT_UNTRUSTED, confined_read_dirs)
            return created

    thread = await run_in_db(_create)
    if spawned_by and not confined_read_dirs:
        from host_access.supervisor import register_host_access_descendant

        register_host_access_descendant(
            parent_thread_id=spawned_by,
            thread_id=thread["id"],
            user_id=user_id,
        )
    if spawned_by and emit_spawn_chip:
        await emit_spawn_chip_marker(
            spawned_by,
            thread["id"],
            title,
            model=model,
            thread_kind=thread_kind,
            provider=provider_label(model),
        )
    emit_thread_created(thread)
    return thread


async def emit_spawn_chip_marker(
    spawner_id: str,
    worker_id: str,
    title: str,
    *,
    model: str | None = None,
    thread_kind: str | None = None,
    provider: str = "delegation",
) -> str | None:
    """Insert and broadcast the existing ``subagent_ref`` spawn chip shape.

    Best-effort after the row exists: a chip failure should not undo thread
    creation, matching the delegation route's historical behavior.
    """
    marker_meta = {
        "type": "subagent_ref",
        "child_thread_id": worker_id,
        "name": title,
        "provider": provider,
        "thread_kind": thread_kind,
        "model": model,
    }
    marker_text = f"Spawned: {title}"
    now = _now()

    try:
        def _insert_marker() -> str | None:
            with write_transaction(None, scope="insert_spawn_chip") as db:
                if not db.execute(
                    "SELECT id FROM threads WHERE id = ?", (spawner_id,)
                ).fetchone():
                    return None
                marker_id = str(uuid.uuid4())
                insert_message(
                    spawner_id,
                    "system",
                    marker_text,
                    marker_meta,
                    msg_id=marker_id,
                    db=db,
                    created_at=now,
                )
                return marker_id

        marker_id = await run_in_db(_insert_marker)
        if marker_id is None:
            return None
        await broadcast_message_rows(spawner_id, (marker_id,))
        return marker_id
    except Exception as exc:
        logger.warning("fresh thread spawn chip insert failed for {}: {}", worker_id, exc)
        return None


def resolve_spawn_working_dir(parent_thread_id: str, db=None) -> tuple[str, str | None]:
    """Resolve a fresh spawn's cwd from the parent thread's project scope."""
    _db = db or get_db()
    try:
        row = _db.execute(
            "SELECT project_id FROM threads WHERE id = ?", (parent_thread_id,)
        ).fetchone()
        project_id = row["project_id"] if row else None
        if project_id:
            _name, planning_root = resolve_project_paths(
                WORKSPACE,
                project_id,
                db=_db,
            )
            if planning_root is not None:
                return str(planning_root), project_id
        return str(WORKSPACE), project_id
    finally:
        if not db:
            _db.close()
