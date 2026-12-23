"""Authenticated browser-pane controls bound to an existing CORSIA thread."""
from __future__ import annotations

from fastapi import APIRouter, File, Header, HTTPException, UploadFile

from infra.auth import authenticate_async
from infra.database import get_db
from infra.db_async import run_read
from infra.queries import get_thread_for_user
from host_access import browser_control, browser_file_chooser, browser_pane
from host_access.browser_session_state import BrowserSessionError, BrowserSetupError
from infra.product_events import emit_product_event

router = APIRouter(prefix="/api/browser", tags=["browser"])


def _user_owns_thread(thread_id: str, user_id: str) -> bool:
    db = get_db()
    try:
        return bool(get_thread_for_user(thread_id, user_id, db=db))
    finally:
        db.close()


async def _owned_thread(thread_id: str, authorization: str = "") -> dict:
    user = await authenticate_async(authorization.removeprefix("Bearer "))
    if not user:
        raise HTTPException(401)
    if not await run_read(_user_owns_thread, thread_id, user["id"]):
        raise HTTPException(404)
    return user


def _http_url(url: str) -> str:
    normalized = browser_control.normalize_browser_url(url)
    if normalized is None:
        raise HTTPException(422, "Browser URL must be http or https")
    return normalized


@router.post("/{thread_id}/open")
async def open_url(
    thread_id: str,
    url: str,
    authorization: str = Header(default=""),
):
    """Start the owned thread's browser at an HTTP(S) URL; an open browser navigates by stream."""
    user = await _owned_thread(thread_id, authorization)
    try:
        result = await browser_pane.open_url(thread_id, _http_url(url))
    except (BrowserSessionError, BrowserSetupError) as exc:
        raise HTTPException(409, str(exc)) from exc
    if result.startswith("Error:"):
        raise HTTPException(409, result)
    emit_product_event("browser_pane", "opened", thread_id=thread_id, user_id=user["id"])
    return {"opened": True}


@router.post("/{thread_id}/file-chooser/{chooser_id}")
async def attach_files(
    thread_id: str,
    chooser_id: str,
    files: list[UploadFile] = File(...),
    authorization: str = Header(default=""),
):
    """Hand the person's picked files to the page field that asked for them."""
    user = await _owned_thread(thread_id, authorization)
    try:
        names = await browser_file_chooser.attach(thread_id, chooser_id, [(file.filename, file.file) for file in files])
    except (ValueError, BrowserSessionError) as exc:
        status = 422 if isinstance(exc, ValueError) else 409
        emit_product_event("browser_pane", "files_refused", thread_id=thread_id, user_id=user["id"],
                           properties={"status": status})
        raise HTTPException(status, str(exc)) from exc
    emit_product_event("browser_pane", "files_attached", thread_id=thread_id, user_id=user["id"],
                       properties={"count": len(names)})
    return {"attached": names}
