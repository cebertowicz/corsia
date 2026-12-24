"""Read-only content-revision endpoint for open artifact tabs.

Split from ``api/files.py`` so the change-signal surface has one home: this
module never writes, never registers a read to a thread, and never emits a
change notification.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException

from api.files_roots import scope_bases
from doceditor.document_scope import MAX_TEXT_BYTES, path_write_allowed, revision as _revision, stat_revision
from infra.auth import authenticate_async, may_access_artifact
from infra import config
from infra.database import get_db
from infra.db_async import run_in_db, run_off_db
from core.system_projection import is_system_projection_path
from registry import models as registry_models
from registry import service as registry_service
from registry.file_types import image_media_type
from registry.path_access import path_allowed
from registry.doc_freshness import artifact_freshness
from registry.document_supervisor import is_multi_person

router = APIRouter(prefix="/api/files", tags=["files"])


def _writable(path: Path, bases: list[Path]) -> bool:
    """Whether the doc API would accept a write here.

    Mirrors the refusals ``PUT /content`` applies to the person's editor: the generated
    System projection is never saved through this API, and everything must sit inside a
    write-allowed scope root. Reporting it on read lets the editor open a tab as ``readonly``
    instead of discovering it only when the first autosave fails. Not mirrored: an agent's
    in-process call (``corsia_api``) is also refused on a workspace context file at save
    time, so for that caller this can read ``True`` where the save fails with
    ``context_read_only``.
    """
    if is_system_projection_path(path, config.WORKSPACE):
        return False
    return path_write_allowed(path, bases)


@router.get("/revision")
async def revision(
    token: str,
    path: str,
    project_id: str | None = None,
    artifact_id: str | None = None,
):
    """Content revision and availability for an already-open document.

    Deliberately read-only: unlike ``GET /content`` it never registers the read
    to a thread and never emits a change notification, so an open editor tab can
    re-check its baseline (on a change nudge or when the window regains focus)
    without generating the very traffic it is watching for.

    ``artifact_id`` makes the registry the authority on *where* a resolved
    artifact currently lives: when the tab's remembered path is gone but the
    artifact still resolves elsewhere, the caller is told the new path so the
    tab relocates instead of going unavailable. A document that is genuinely
    gone reports ``exists: false`` rather than 404, so the tab can show its
    explicit unavailable state instead of a transport error. ``gone`` then says
    whether text already open there may stay on screen (``_gone``).

    An image's revision comes from its size and modification time and its bytes are never read;
    a text document's is the sha256 of its bytes, hashed after the database connection is released.
    """
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(401)

    def _locate():
        db = get_db()
        try:
            bases = scope_bases(project_id, db)
            found = _find_candidate(path, artifact_id, user["id"], bases, db)
            if found is None:
                return _unavailable(_gone(path, artifact_id, user["id"], bases, db))
            candidate, art = found
            resolved_artifact_id = (art or {}).get("id")
            st = candidate.stat()
            # An image is never opened as text, so its ceiling is the image one.
            media_type = image_media_type(candidate)
            if media_type and st.st_size > config.MAX_IMAGE_UPLOAD_BYTES:
                raise HTTPException(413, "Image too large to display")
            if not media_type and st.st_size > MAX_TEXT_BYTES:
                raise HTTPException(413, "File too large for the doc editor")
            return {
                "exists": True,
                "path": str(candidate),
                "revision": stat_revision(st) if media_type else None,
                "media_type": media_type,
                "size": st.st_size,
                "writable": _writable(candidate, bases),
                "artifact_id": resolved_artifact_id,
                "artifact": art,
                "freshness": artifact_freshness(art, candidate, db=db, multi_person=is_multi_person(db), user_id=user["id"]),
                "gone": None,
            }
        finally:
            db.close()

    def _vanished():
        db = get_db()
        try:
            return _unavailable(_gone(path, artifact_id, user["id"], scope_bases(project_id, db), db))
        finally:
            db.close()

    located = await run_in_db(_locate)
    if located["exists"] and located["revision"] is None:
        try:
            located["revision"] = await run_off_db(_text_revision, Path(located["path"]))
        except OSError:
            return await run_in_db(_vanished)
    return located


def _find_candidate(path: str, artifact_id: str | None, user_id: str, bases: list[Path], db) -> tuple[Path, dict | None] | None:
    """The file a probe is about and its registry identity, or None when it is not available to this user."""
    if artifact_id:
        # A known identity controls both access and location. Do not fall
        # back to a remembered path, which could be stale or now unrelated.
        art = registry_models.get_artifact(artifact_id, db=db)
        if art is None or art["state"] != "active":
            return None
        if not may_access_artifact(art["parent_thread_id"], user_id, db=db):
            # A revision probe only serves an already-open tab. Returning the
            # same unavailable shape as a retired/missing identity avoids
            # revealing whether an inaccessible artifact id exists.
            return None
        candidate = _artifact_path(art, bases, db)
        return None if candidate is None else (candidate, art)
    try:
        candidate = Path(path).expanduser().resolve()
    except OSError:
        return None
    if not path_allowed(candidate, bases, db=db):
        raise HTTPException(400, "Path is outside this scope's roots")
    if not candidate.is_file():
        return None
    return candidate, registry_service.resolve_file_identity(str(candidate), db=db)


def _text_revision(path: Path) -> str:
    return _revision(path.read_bytes())


def _gone(path: str, artifact_id: str | None, user_id: str, bases: list[Path], db) -> str | None:
    """Why a tab's path holds no file: ``missing`` (deleted or moved outside CORSIA), ``moved`` (by CORSIA), else None.

    None whenever a file is still there, because a save could then reach it, and whenever the reader may not
    open the document, so the answer is the one an unknown document gets.
    """
    try:
        candidate = Path(path).expanduser().resolve()
    except OSError:
        return None
    if candidate.exists() or not path_allowed(candidate, bases, db=db):
        return None
    if artifact_id:
        art = registry_models.get_artifact(artifact_id, db=db)
        if art is None or not may_access_artifact(art["parent_thread_id"], user_id, db=db):
            return None
        # Outside this scope's roots, or _find_candidate would have relocated the tab there.
        if art["state"] == "active" and art.get("path") and Path(art["path"]).is_file():
            return "moved"
    left = registry_service.find_file_identity(str(candidate), db=db)
    promoted = left is not None and registry_models.retired_cause(left["id"], db=db) == "promoted"
    return "moved" if promoted else "missing"


def _unavailable(gone: str | None) -> dict:
    """Canonical response for a previously open document that is no longer usable."""
    return {
        "exists": False, "path": None, "revision": None, "media_type": None,
        "size": None, "writable": False, "artifact_id": None,
        "artifact": None, "freshness": None, "gone": gone,
    }


def _artifact_path(row: dict, bases: list[Path], db) -> Path | None:
    """Resolve the registry-authoritative current document path."""
    raw = row.get("path") or row.get("external_id")
    if not raw:
        return None
    try:
        candidate = Path(str(raw)).expanduser().resolve()
    except OSError:
        return None
    if not candidate.is_file() or not path_allowed(candidate, bases, db=db):
        return None
    return candidate
