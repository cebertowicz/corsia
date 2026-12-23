"""The batched save of client-remapped comment anchor offsets.

Split out of ``api.doc_comments`` so each file carries one concern: comment
content, and the offsets a client recomputes for comments that already exist.
Mounted on the doc-comments router, so the URLs are unchanged.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel

from api.doc_comment_access import _artifact_for_write
from doceditor import snapshot_reanchor
from doceditor.doc_text import read_doc_text
from infra.auth import authenticate_async
from infra.database import get_db
from infra.db_async import run_in_db
from registry import models as registry_models


class PositionUpdates(BaseModel):
    updates: list[dict]  # [{id, from_off, to_off}]


def add_position_routes(router) -> None:
    @router.post("/artifacts/{artifact_id}/comments/positions")
    async def update_positions(artifact_id: str, token: str, body: PositionUpdates):
        """Persist client-remapped anchor offsets (batched on autosave flush)."""
        user = await authenticate_async(token)
        if not user:
            raise HTTPException(401)

        def _update():
            db = get_db()
            try:
                live_id = _artifact_for_write(artifact_id, user["id"], db)
                artifact = registry_models.get_artifact(live_id, db=db)
                from doceditor.live_tools import find_live
                if artifact and artifact.get("path") and find_live(Path(artifact["path"])) is not None:
                    raise HTTPException(409, "Live comment positions are saved by the server")
                try:
                    text = read_doc_text(artifact["path"] if artifact else None)
                except (OSError, ValueError):
                    text = None
                def verify_text():
                    current_artifact = registry_models.get_artifact(live_id, db=db)
                    current_path = current_artifact.get('path') if current_artifact else None
                    if current_path and find_live(Path(current_path)) is not None:
                        raise HTTPException(409, 'Live comment positions are saved by the server')
                    try:
                        current_text = read_doc_text(current_path)
                    except (OSError, ValueError):
                        current_text = None
                    if current_path != (artifact.get('path') if artifact else None) or current_text != text:
                        raise HTTPException(409, 'Document changed while saving comment positions')
                try:
                    return snapshot_reanchor.persist_client_positions(db, live_id, text, body.updates, verify_text=verify_text)
                except snapshot_reanchor.AnchorConflict as exc:
                    raise HTTPException(409, 'Comment changed while saving positions') from exc
            finally:
                db.close()

        return {"updated": await run_in_db(_update)}