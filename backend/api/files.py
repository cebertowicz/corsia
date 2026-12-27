"""Documents file tree, content, write, and registration API."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from api.files_roots import (
    annotate,
    artifact_index,
    scope_bases,
    shared_projector,
    tree_roots,
    walk,
)
from doceditor.document_save import DocumentSave, DocumentSaveError, save_document_text
from doceditor.document_save_errors import EDITOR_STALE_CODE, EDITOR_STALE_MESSAGE
from doceditor.document_save_errors import MISSING_SAVE_MESSAGE
from doceditor.document_scope import UI_THREAD
from doceditor import health_records
from infra import config
from infra.auth import authenticate_async, owns_thread
from infra.database import get_db
from infra.db_async import run_in_db, run_off_db, run_read
from registry import service as registry_service
from registry.path_access import path_allowed

router = APIRouter(prefix="/api/files", tags=["files"])


# nosniff keeps the declared type authoritative; the sandboxed policy makes a scripted file inert
# even if someone navigates to its URL directly.
INERT_FILE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
}


class ImageFileResponse(FileResponse):
    """Stream images with fewer worker handoffs while retaining FileResponse semantics."""

    # Basis: paired in-process timing against Starlette's 64 KiB default, four
    # competing threads at a 20 us switch interval: 1 MiB won 5/5 pairs, median
    # elapsed ratio 0.177 (one 4.7 MB image) and 0.166 (three at once). Method,
    # host load and numbers: cebertowicz/corsia#3639 description.
    chunk_size = 1024 * 1024


@router.get("/tree")
async def tree(token: str, project_id: str | None = None, nodes: bool = True):
    """The scope's doc roots, each a flat (pruned, capped) node list.

    With ``nodes=false`` the answer is the roots alone — id, label, kind, path.
    A chat link only resolves its target against the root paths, so it asks for
    these and the walk, the artifact index and the annotation never run.
    """
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)

    def _tree():
        db = get_db()
        try:
            roots = tree_roots(project_id, db)
            # An agent's own call (corsia_api) lists no folder its file tools can't open.
            closed = {}
            if user.get("token_kind") == "internal":
                from tools.project_fence import fence_for_thread

                closed = {"closed": fence_for_thread(user["thread_id"], db=db).matching_root}
                roots = [root for root in roots if not closed["closed"](Path(root["path"]))]
            if not nodes:
                return {"roots": roots}
            by_path = artifact_index(db)
            project = shared_projector(db, user_id=user["id"])
            for r in roots:
                path = Path(r["path"])
                walked, capped = walk(path, **closed)
                annotate(walked, path, by_path, project)
                r["nodes"] = walked
                r["capped"] = capped
            return {"roots": roots}
        finally:
            db.close()

    return await run_in_db(_tree)


@router.get("/content")
async def content(token: str, path: str, project_id: str | None = None, thread_id: str | None = None, raw: bool = False):
    """One file's text. With ``thread_id``, registers the open to that thread.

    ``raw`` serves an image file's bytes with its image Content-Type instead.
    """
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)

    if raw:
        from api.files_load import read_image_file

        image, media_type = await run_in_db(read_image_file, path, project_id)
        return ImageFileResponse(image, media_type=media_type, headers={
            **INERT_FILE_HEADERS, "Cache-Control": "private, no-cache",
        })

    from api.files_load import read_document

    result = await run_in_db(read_document, path, user["id"], project_id, thread_id)
    recorded = result.pop("_history")
    # The path CORSIA keeps this file's versions under, or null when it keeps none. The lookup below reads the latest
    # version only, so the viewer asks the version list when this is set and that found nothing.
    result["history_path"] = str(recorded[0]) if recorded else None
    if recorded:
        from infra.document_history import history_offered

        # The repository is read from Git once per workspace; the open asks whether HEAD holds the file
        # (one lookup, whatever the history's length).
        result["history"] = await run_off_db(history_offered, Path(config.WORKSPACE), recorded)
    else:
        result["history"] = False
    notification = result.pop("_notification")
    if thread_id:
        await run_read(registry_service.notify_changed, notification)
    return result


@router.get("/history")
async def document_history(token: str, path: str, project_id: str | None = None,
                           thread_id: str | None = None, commit: str | None = None):
    """Recorded versions or the text of one version, without changing the workspace."""
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)
    from api.files_history import history

    return await run_off_db(history, path, user["id"], project_id, thread_id, commit)


class RestoreBody(BaseModel):
    path: str
    version: str
    base_sha256: str
    project_id: str | None = None
    thread_id: str | None = None


@router.post("/history/restore")
async def restore_version(token: str, body: RestoreBody):
    """Record an earlier version as the newest one, if the document is still what the person saw."""
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)
    from api.files_history import restore

    return await restore(body.path, body.version, body.base_sha256, user["id"], body.project_id, body.thread_id)


class WriteBody(BaseModel):
    path: str
    text: str
    description: str | None = None
    project_id: str | None = None
    thread_id: str | None = None
    create: bool = False  # allow creating a new file (New document)
    #: SHA-256 of the bytes the editor's tab started from. Optional: an
    #: older client omits it and keeps the plain-overwrite behavior it always had.
    expected_sha256: str | None = None


DOCUMENT_SAVE_HTTP_STATUS = {
    "project_not_found": 404,
    "thread_not_found": 404,
    "no_such_file": 404,
    "context_read_only": 403,
    "outside_scope": 400,
    "too_large": 413,
    "already_exists": 409,
    "moved": 409,
    "not_a_file": 400,
    "invalid_skill": 422,
    "stale": 409,
    "history_off": 409,
    "save_failed": 503,
    "document_live": 409,
    "store_damaged": 409,
    "store_unavailable": 409,
    "durable_write_policy": 403,
}


def document_save_http_exception(exc: DocumentSaveError) -> HTTPException:
    return HTTPException(
        DOCUMENT_SAVE_HTTP_STATUS[exc.kind],
        exc.detail if exc.detail is not None else exc.message,
    )


#: The editor save refusals the health event names, by the save's own kind.
_REFUSED_SAVE_WORDS = {"stale": "stale_base", "no_such_file": "file_gone"}


@router.put("/content")
async def write_content(token: str, body: WriteBody):
    """Persist the editor's autosave. With ``expected_sha256`` the save is refused
    (409 ``stale_base``) unless the file still holds those bytes, so an outside edit
    is never overwritten; without it (an older client, or a base the client cannot
    hash) the write is a plain overwrite, as it always was. Registers the write to the
    thread when one is in scope (register-on-write, registry §0.0 1.4).
    """
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)
    fields = body.model_dump()
    expected_sha256 = fields.pop("expected_sha256")
    try:
        return await save_document_text(DocumentSave(**fields), user["id"], expected_sha256=expected_sha256)
    except DocumentSaveError as exc:
        # Recorded before the answer goes out, and a recording failure never changes this refusal.
        if word := _REFUSED_SAVE_WORDS.get(exc.kind):
            await run_in_db(health_records.save_refused, body.path, body.project_id, word)
        if exc.kind == "no_such_file":
            # The tab keys on the code: once the person has read this, closing drops the text, as it says.
            raise HTTPException(404, {"code": exc.kind, "message": MISSING_SAVE_MESSAGE}) from exc
        if exc.kind == "stale":
            # The writer's own stale lines are worded for suggestion batches and live writes.
            # Typed text is different: nothing retries, the tab keeps it, and the person decides.
            raise HTTPException(409, {"code": EDITOR_STALE_CODE, "message": EDITOR_STALE_MESSAGE}) from exc
        raise document_save_http_exception(exc) from exc



class RegisterBody(BaseModel):
    path: str
    project_id: str | None = None
    thread_id: str | None = None


@router.post("/register")
async def register(token: str, body: RegisterBody):
    """Materialize an artifact row for a path (first-comment / explicit pin)."""
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)

    from api.files_load import missing_file

    def _register():
        db = get_db()
        try:
            if body.thread_id and not owns_thread(body.thread_id, user["id"], db=db):
                raise HTTPException(404, "Thread not found")
            bases = scope_bases(body.project_id, db)
            try:
                p = Path(body.path).expanduser().resolve(strict=True)
            except OSError as e:
                raise missing_file(e) from e
            if not path_allowed(p, bases, db=db):
                raise HTTPException(400, "Path is outside this scope's roots")
            row = registry_service.register_write_strict(
                body.thread_id or UI_THREAD,
                str(p),
                db=db,
            )
            return {
                "artifact": row,
                "_notification": row or {
                    "integration": "workspace",
                    "type": registry_service.classify(p),
                    "external_id": str(p),
                },
            }
        finally:
            db.close()

    result = await run_in_db(_register)
    notification = result.pop("_notification")
    if body.thread_id:
        await run_read(registry_service.notify_changed, notification)
    return result
