"""Canonical validated document load shared by HTTP and live WebSocket opens."""
import logging
import sqlite3
from pathlib import Path

from fastapi import HTTPException

from api.files_revision import _writable
from api.files_roots import scope_bases
from doceditor.document_scope import MAX_TEXT_BYTES, revision, UI_THREAD
from infra import config
from infra.auth import owns_thread
from infra.database import get_db
from registry import service as registry_service
from registry.file_types import image_media_type
from connections.mail.email_document import email_draft_view, parse_document
from tools.reviewed_drafts import draft_record_at
from registry.path_access import ReadRefused, checked_read, shared_context_path
from registry.doc_freshness import artifact_freshness
from registry.document_supervisor import is_multi_person, ownership as document_ownership
from registry.instruction_owners import owner_agents_at
from registry.identity_bridge import written_row
from registry.removal_needed import opened_missing

#: Typed ``detail.code`` of the 415 a text open answers for an image file.
IMAGE_FILE_CODE = "image_file"
log = logging.getLogger(__name__)


def _live_open_setup(p: Path, project_id: str | None, thread_id: str | None, db) -> None:
    """Validated load calls the runtime's common identity setup.

    It lands before register-on-read can claim ownership. A failure refuses
    the open with a typed reason; opening again retries it.
    """
    from infra import config
    from infra.guidance_targets import guidance_target
    from doceditor.live_admission import OpenRefused
    from doceditor.live_publication_record import WriteActor
    from doceditor.live_runtime import get_documents
    from registry.shared_write_errors import DurableWritePolicyError
    if guidance_target(p, config.WORKSPACE) is not None:
        return
    manager = get_documents()
    if manager is None:
        raise OpenRefused("service_unavailable", "Live document service is unavailable")
    actor = WriteActor(thread_id or UI_THREAD, project_id, direct_user=True)
    try:
        manager.setup_shared(p, actor, db=db)
    except DurableWritePolicyError:
        # A policy refusal is a decision, not a failed setup.
        raise
    except (OSError, sqlite3.Error) as error:
        raise OpenRefused("setup_failed", f"Document setup failed; open it again to retry ({error})") from error


def missing_file(exc: Exception) -> HTTPException:
    """The 404 for a path that doesn't resolve. The system's reason names a local path, so only the log keeps it."""
    log.warning("No such file: %s", exc)
    return HTTPException(404, "No such file")


def checked_read_path(path: str, project_id: str | None, db) -> tuple[Path, list[Path]]:
    """The read-scope gate (``checked_read``) for one project's roots, answered over HTTP.

    404 for a missing path, 400 for one outside the scope or not a file.
    """
    bases = scope_bases(project_id, db)
    try:
        return checked_read(path, bases, db=db), bases
    except ReadRefused as exc:
        if exc.reason == "missing":
            opened_missing(path, "person")
            raise missing_file(exc) from exc
        detail = "Path is outside this scope's roots" if exc.reason == "outside" else "Not a file"
        raise HTTPException(400, detail) from exc


def _registered_by_snapshot(thread_id: str, p: Path, artifact_id: str, db) -> dict | None:
    """This thread's row when the open's snapshot read already registered this file, read without a writer.

    Registration ran in full moments ago; registering again would only restamp it. A claim that names
    another identity, or a thread with no live registration of it, registers as usual.
    """
    existing = registry_service.find_file_identity(str(p), db=db)
    if existing is None or existing["id"] != artifact_id or existing["state"] != "active":
        return None
    registered = db.execute(
        "SELECT 1 FROM artifact_registrations WHERE artifact_id=? AND parent_thread_id=? AND retired_at IS NULL",
        (artifact_id, thread_id),
    ).fetchone()
    return written_row(db, artifact_id, thread_id) if registered else None


def read_document(path: str, user_id: str, project_id: str | None, thread_id: str | None,
                  *, live_open: bool = False, registered_artifact_id: str | None = None) -> dict:
    """Validate one existing file, read its bytes, and resolve canonical identity.

    ``registered_artifact_id`` is the identity this open's snapshot read just registered: when it is
    still this file's identity and this thread's registration, this read takes no write.
    """
    db = get_db()
    try:
        if thread_id and not owns_thread(thread_id, user_id, db=db):
            raise HTTPException(404, "Thread not found")
        p, bases = checked_read_path(path, project_id, db)
        writable = _writable(p, bases)
        # A context file every scope reads but this viewer cannot save takes no write here.
        needs_setup = writable or not shared_context_path(p, db=db)
    finally:
        db.close()
    if image_media_type(p):
        # The viewer reads this code to open the file as an image instead; it is never opened as text.
        raise HTTPException(415, {"code": IMAGE_FILE_CODE, "message": "This file is an image"})
    st = p.stat()
    if st.st_size > MAX_TEXT_BYTES:
        raise HTTPException(413, "File too large for the doc editor")
    raw = p.read_bytes()
    if b"\x00" in raw[:8192]:
        raise HTTPException(415, "Binary file")
    text = raw.decode("utf-8", errors="replace")
    db = get_db()
    try:
        if live_open and needs_setup:
            _live_open_setup(p, project_id, thread_id, db)
        artifact_type = registry_service.classify(p)
        if thread_id:
            art = registered_artifact_id and _registered_by_snapshot(thread_id, p, registered_artifact_id, db)
            art = art or registry_service.register_write_strict(thread_id, str(p), db=db)
        else:
            art = registry_service.resolve_file_identity(str(p), db=db)
        multi_person = is_multi_person(db)
        freshness = artifact_freshness(art, p, db=db, multi_person=multi_person, user_id=user_id)
        # Only a registered file shows an owner. Each write above commits its own transaction, so this read
        # (a standards file's workflow is read from disk) holds no write lock.
        ownership = document_ownership(
            db, art, user_id=user_id, workspace=config.WORKSPACE, multi_person=multi_person,
            owner_agents=owner_agents_at(p, workspace=config.WORKSPACE, db=db),
        ) if art else None
        draft = draft_record_at(p, "email", db=db)
    finally:
        db.close()
    if draft and draft["state"] != "open":
        # A sent or declined draft stays as it went, read-only. It opens as an email only in the current format:
        # drafts settled before that format open as the file they were saved as.
        writable = False
        draft = draft if parse_document(text) is not None else None
    notification = art or {"integration": "workspace", "type": artifact_type, "external_id": str(p)}
    from infra.guidance_targets import document_target, guidance_target

    # Guidance files and documents are recorded, a faulted one included so History shows its fault.
    # Whether this file has history is decided by its one owner, api/files.py content, which also asks
    # Git whether history is off for the whole workspace, off the database pool.
    target = guidance_target(p, config.WORKSPACE)
    document = document_target(p, config.WORKSPACE) if target is None else None
    recorded = target is not None or document is not None
    return {"text": text, "size": st.st_size, "mtime": st.st_mtime,
            "revision": revision(raw), "writable": writable, "artifact": art,
            "freshness": freshness, "ownership": ownership, "_recorded": recorded,
            # The draft record makes this file an email draft, which the viewer opens as an email.
            "email_draft": email_draft_view(draft["id"], text, draft["state"]) if draft else None,
            "_document": (p, document) if document else None,
            "_notification": notification}


def read_image_file(path: str, project_id: str | None) -> tuple[Path, str]:
    """Validate one workspace image for raw serving: scope check, then type and size.

    Read-only by design: serving bytes never registers the read or notifies.
    """
    db = get_db()
    try:
        p, _ = checked_read_path(path, project_id, db)
    finally:
        db.close()
    media_type = image_media_type(p)
    if media_type is None:
        raise HTTPException(415, "Not an image file")
    if p.stat().st_size > config.MAX_IMAGE_UPLOAD_BYTES:
        raise HTTPException(413, "Image too large to display")
    return p, media_type
