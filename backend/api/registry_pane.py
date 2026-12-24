"""Registry API — the thread artifact pane's lifecycle surface.

Split out from ``api/registry.py`` so that module stays inside its code-health
budget, following the same precedent as ``api/registry_ownership.py``.

- ``GET /api/threads/{id}/artifacts`` — the hierarchical thread pane payload
  (``nodes`` / ``needs_attention`` / ``history``; see ``registry.view``). The
  read itself is side-effect free; safe reconcile repair is scheduled as a
  background task once the response is sent. The rows cleanup removed are not a
  second list: the view puts them in the ``Deleted`` group inside ``nodes``.
- ``GET`` / ``POST /api/threads/{id}/artifacts/reconcile`` — reconcile
  preview (read-only dry-run) and apply (idempotent repair).
- ``POST /api/artifacts/{id}/relocate`` — identity-preserving local file move.

Ownership is checked the same way as the rest of the thread routes.
"""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, HTTPException
from loguru import logger
from pydantic import BaseModel

from doceditor import feedback_state
from infra.auth import authenticate_async, is_owner_sentinel, may_access_artifact
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db, run_read
from infra.queries import get_thread_for_user
from registry import models, service, view
from registry.doc_freshness import mark_verified
from registry.identity_bridge import PANE_REGISTRATION_STATES, normalized_row_by_id
from registry.shared_principals import UI_PRINCIPAL

router = APIRouter(prefix="/api", tags=["registry"])


# Threads with a repair pass already running. Several panes refetching the
# same thread after one broadcast would otherwise each start an identical scan.
# Process-global: this coalesces within one backend process only, and does not
# coordinate across processes. That matches how the pane is served today; a
# multi-process deployment would need a shared lock, not a wider set.
_reconcile_in_flight: set[str] = set()

# Threads whose in-flight pass was triggered again before it finished.
_reconcile_rerun_requested: set[str] = set()


async def _reconcile_after_response(thread_id: str) -> None:
    """Run safe reconcile repair after the pane response has been sent.

    Reading the pane must not mutate, but automatic repair is still
    expected: an applied mutation broadcasts ``artifacts_changed`` and the
    client refetches, so a repaired row disappears shortly after the read.
    Failures are logged, never raised - there is no client left to answer.

    A trigger arriving mid-pass is recorded, never dropped: the running pass
    may already be past its candidate scan, so a file deleted in between
    would otherwise wait for some later unrelated fetch to notice it. A pass
    that starts after the last trigger has necessarily observed everything
    that trigger could want repaired, which is what ends the loop.
    """
    if thread_id in _reconcile_in_flight:
        _reconcile_rerun_requested.add(thread_id)
        return
    _reconcile_in_flight.add(thread_id)
    try:
        while True:
            _reconcile_rerun_requested.discard(thread_id)
            try:
                await run_in_db(
                    lambda: view.reconcile_for_thread(thread_id, mode="apply")
                )
            except Exception as exc:
                logger.warning(
                    f"background artifact reconcile failed for {thread_id}: {exc!r}"
                )
            if thread_id not in _reconcile_rerun_requested:
                return
    finally:
        _reconcile_in_flight.discard(thread_id)
        _reconcile_rerun_requested.discard(thread_id)


class ArtifactKeepPatch(BaseModel):
    thread_id: str


@router.patch("/artifacts/{artifact_id}/keep")
async def patch_artifact_keep(artifact_id: str, token: str, body: ArtifactKeepPatch):
    """Restart the Keep period for any file this thread's Files list shows.

    Keep is offered on every row with a leave date, and the list shows subscribed
    rows too, so the route takes the list's own registration states. A shared
    workspace or project file (sentinel owner) is readable by any signed-in
    person, so its access is this thread's own row.
    """
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)
    if not body.thread_id.strip():
        raise HTTPException(400, "thread_id is required")

    def _keep() -> dict | None:
        from registry.keep_store import keep_artifact

        db = get_db()
        try:
            with write_transaction(db, scope="person_keep_artifact"):
                if get_thread_for_user(body.thread_id, user["id"], db=db) is None:
                    return None
                owner = models.get_artifact(artifact_id, db=db)
                if owner is None or (not is_owner_sentinel(owner["parent_thread_id"])
                                     and not may_access_artifact(owner["parent_thread_id"], user["id"], db=db)):
                    return None
                row = normalized_row_by_id(db, artifact_id, parent_thread_id=body.thread_id,
                                           registration_states=PANE_REGISTRATION_STATES)
                if row is None or not keep_artifact(artifact_id, kind="person", by_id=user["id"],
                                                    source="manual", db=db):
                    return None
                return row
        finally:
            db.close()

    row = await run_in_db(_keep)
    if row is None:
        raise HTTPException(404, "Artifact not found")
    await run_read(service.notify_changed, row)
    return {"artifact": row}


@router.get("/threads/{thread_id}/artifacts")
async def get_thread_artifacts(
    thread_id: str, token: str, background: BackgroundTasks,
):
    """Return the artifact pane for a thread the caller owns."""
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)

    def _owns() -> bool:
        return get_thread_for_user(thread_id, user["id"]) is not None

    if not await run_in_db(_owns):
        raise HTTPException(404, "Thread not found")

    def _pane():
        pane = view.pane_for_thread(thread_id)
        db = get_db()
        try:
            return feedback_state.annotate_pane(pane, user["id"], db=db)
        finally:
            db.close()

    pane = await run_in_db(_pane)
    background.add_task(_reconcile_after_response, thread_id)
    return pane


@router.get("/threads/{thread_id}/artifacts/reconcile")
async def reconcile_thread_artifacts(thread_id: str, token: str):
    """Return a dry-run of known artifact pane repairs for a thread."""
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)

    def _owns() -> bool:
        return get_thread_for_user(thread_id, user["id"]) is not None

    if not await run_in_db(_owns):
        raise HTTPException(404, "Thread not found")

    return await run_in_db(lambda: view.reconcile_for_thread(thread_id, mode="preview"))


@router.post("/threads/{thread_id}/artifacts/reconcile")
async def apply_thread_artifact_reconcile(thread_id: str, token: str):
    """Idempotently apply known artifact pane repairs for a thread."""
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)

    def _owns() -> bool:
        return get_thread_for_user(thread_id, user["id"]) is not None

    if not await run_in_db(_owns):
        raise HTTPException(404, "Thread not found")

    return await run_in_db(lambda: view.reconcile_for_thread(thread_id, mode="apply"))


@router.post("/artifacts/{artifact_id}/verify")
async def verify_artifact_endpoint(artifact_id: str, token: str):
    """Mark one accessible shared document verified by the direct user."""
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)

    def _verify():
        db = get_db()
        try:
            artifact = models.get_artifact(artifact_id, db=db)
            if artifact is None or not may_access_artifact(
                artifact["parent_thread_id"], user["id"], db=db
            ):
                return "not_found", None
            try:
                verified = mark_verified(artifact_id, UI_PRINCIPAL, db=db)
            except PermissionError as exc:
                return "forbidden", str(exc)
            except ValueError as exc:
                return "bad_request", str(exc)
            return "ok", verified
        finally:
            db.close()

    status, result = await run_in_db(_verify)
    if status == "not_found":
        raise HTTPException(404, "Artifact not found")
    if status == "forbidden":
        raise HTTPException(403, result)
    if status == "bad_request":
        raise HTTPException(400, result)
    await run_read(service.notify_changed, result)
    return {"artifact": result}


class ArtifactRelocateBody(BaseModel):
    thread_id: str
    target_path: str


@router.post("/artifacts/{artifact_id}/relocate")
async def relocate_artifact_endpoint(
    artifact_id: str, token: str, body: ArtifactRelocateBody,
):
    """Move an artifact's backing file, preserving its identity."""
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)

    from registry.relocate import RelocationError, checked_source_path, relocate_artifact

    def _relocate(*, move: bool, held=None):
        db = get_db()
        try:
            if get_thread_for_user(body.thread_id, user["id"], db=db) is None:
                return "not_found", None
            try:
                if not move:
                    return "ok", checked_source_path(
                        artifact_id, body.target_path, actor_thread_id=body.thread_id, db=db,
                    )
                artifact = relocate_artifact(
                    artifact_id, body.target_path,
                    actor_thread_id=body.thread_id, db=db, held_path=held,
                )
            except RelocationError as exc:
                return "bad_request", str(exc)
            return "ok", artifact
        finally:
            db.close()

    from doceditor.live_move_hold import DocumentNotSaved, hold_for_move
    from doceditor.live_runtime import get_documents

    # Every check that can refuse runs first and holds nothing: a refused request closes nobody's document.
    status, result = await run_in_db(_relocate, move=False)
    if status == "ok":
        try:
            documents = get_documents()
            held = result
            if documents is None:
                status, result = await run_in_db(_relocate, move=True, held=held)
            else:
                # A person may have this file open: their typing is saved into it before it moves.
                async with hold_for_move(documents, held):
                    status, result = await run_in_db(_relocate, move=True, held=held)
        except DocumentNotSaved as error:
            raise HTTPException(409, str(error))
    if status == "not_found":
        raise HTTPException(404, "Thread not found")
    if status == "bad_request":
        raise HTTPException(400, result)
    return {"artifact": result}
