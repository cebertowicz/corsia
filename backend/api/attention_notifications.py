"""Mark Activity's notifications read: documents, and tasks and decisions."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from api.doc_comment_access import _artifact_for_read
from doceditor import comment_thread_views
from infra import item_comment_replies
from infra.auth import require_user_header_only
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db

router = APIRouter()


class NotificationDocument(BaseModel):
    artifact_id: str
    through_reply_id: str


class NotificationItem(BaseModel):
    """A task or decision by its Activity key, and the newest answer its row showed."""

    item: str
    thread_id: str
    through_answer_id: str


class NotificationsReadBody(BaseModel):
    documents: list[NotificationDocument] = []
    items: list[NotificationItem] = []


def _mark_notifications_read(user_id: str, documents: list[NotificationDocument]) -> None:
    db = get_db()
    try:
        # Authorize every document before anything is written.
        live = [(_artifact_for_read(doc.artifact_id, user_id, db), doc.through_reply_id) for doc in documents]
    finally:
        db.close()
    try:
        comment_thread_views.mark_documents_read(user_id, live)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="reply not found") from exc


def _mark_read(user_id: str, body: NotificationsReadBody) -> None:
    """Resolve every item before the documents are written, so a refusal of either writes nothing."""
    db = get_db()
    try:
        shown = [
            (row.thread_id, row.item,
             item_comment_replies.shown_through(db, user_id, row.thread_id, row.item, row.through_answer_id))
            for row in body.items
        ]
        if body.documents:
            _mark_notifications_read(user_id, body.documents)
        if shown:
            with write_transaction(db, scope="mark_items_read") as connection:
                for thread_id, item, through in shown:
                    item_comment_replies.mark_read(connection, user_id, thread_id, item, through)
    except (ValueError, LookupError) as exc:
        raise HTTPException(status_code=404, detail="reply not found") from exc
    finally:
        db.close()


@router.post("/notifications/read")
async def post_notifications_read(body: NotificationsReadBody,
                                  user: dict = Depends(require_user_header_only)):
    """Mark documents and items read up to the replies shown; later replies remain unread."""
    from api.attention import QUEUE_ITEMS_CAP

    count = len(body.documents) + len(body.items)
    if count > QUEUE_ITEMS_CAP:
        raise HTTPException(status_code=422, detail="Too many documents")
    await run_in_db(lambda: _mark_read(user["id"], body))
    return {"read": count}
