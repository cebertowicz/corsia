"""Post chat comments, read their threads, and record when a person has seen an answer."""

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException
from loguru import logger
from pydantic import BaseModel

from doceditor.reply_attention import chat_reply_items
from doceditor import health_records
from infra.auth import owns_thread, require_user_header_only
from infra.chat_comment_answers import has_comment_cid
from infra.chat_comment_index import attach_comments, comment_only
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db, run_read
from infra.failure_reference import ReferencedHTTPException, new_error_reference
from infra.queries import get_thread_for_user
from infra.send_types import SendRejected

router = APIRouter(prefix="/api", tags=["chat-comments"])


class ThreadsRequest(BaseModel):
    message_ids: list[str]


def _threads(user_id: str, thread_id: str, message_ids: list[str]) -> dict | None:
    db = get_db()
    try:
        if not owns_thread(thread_id, user_id, db=db):
            return None
        targets = [{'id': message_id, 'role': 'assistant'} for message_id in message_ids]
        attach_comments(db, thread_id, user_id, targets)
        replies = chat_reply_items(db, user_id, thread_id)
        return {'messages': targets, **({'chat_reply_items': replies} if replies else {})}
    finally:
        db.close()


@router.post('/threads/{thread_id}/chat-comment-threads')
async def chat_comment_threads(thread_id: str, body: ThreadsRequest, user: dict = Depends(require_user_header_only)):
    result = await run_read(lambda: _threads(user['id'], thread_id, body.message_ids))
    if result is None:
        raise HTTPException(404)
    return result


class PostRequest(BaseModel):
    input_id: str = ''
    comment: dict | None = None
    viewing_document: dict | None = None
    reasoning_effort: str | None = None
    # The comment input whose delivery ended; its comments are posted again in its place.
    retry_of: str | None = None


def _is_comment_input(thread_id: str, message_id: str) -> bool:
    """Whether this row is a comment-only input, the only kind this route retries."""
    db = get_db()
    try:
        row = db.execute(
            "SELECT content,metadata FROM messages WHERE id=? AND thread_id=? AND role='user'",
            (message_id, thread_id),
        ).fetchone()
    finally:
        db.close()
    try:
        return row is not None and comment_only(row[0], json.loads(row[1] or '{}'))
    except ValueError:
        return False


def _settled(thread_id: str, message_id: str) -> bool:
    """Whether this input's delivery settled with no Retry to offer: it was delivered or cancelled."""
    db = get_db()
    try:
        row = db.execute(
            "SELECT delivery_state FROM messages WHERE id=? AND thread_id=?", (message_id, thread_id),
        ).fetchone()
    finally:
        db.close()
    return row is not None and row[0] in ('delivered', 'cancelled')


def _failed(status: int, code: str, reference: str | None = None) -> ReferencedHTTPException:
    """A failure the person can only retry, malformed requests included: a system failure (COPY-STANDARD C10).

    The API's error handler logs it under its reference, with the chained cause, and the box shows that reference.
    """
    return ReferencedHTTPException(status, code, reference or new_error_reference())


def _refused(exc: SendRejected) -> HTTPException:
    """The code a comment's box or Retry toast words for an input refused before it was stored.

    One code per known cause (C11). The refusal's own text is written for chat's composer, so it never passes.
    """
    from infra.input_admission import CHECKPOINT_CONFIGURATION_IMPOSSIBLE

    cause = exc.metadata.get('cause')
    if cause == 'comment_check_failed':
        return _failed(500, cause, exc.metadata.get('reference'))
    if cause == 'comment_quote_gone':
        return HTTPException(400, cause)
    if cause == CHECKPOINT_CONFIGURATION_IMPOSSIBLE:
        return HTTPException(409, 'comment_model_cap')
    if exc.status_code == 404:
        return HTTPException(404, 'chat_not_found')
    return _failed(exc.status_code, 'comment_not_sent')


def _owned_thread(user_id: str, thread_id: str):
    db = get_db()
    try:
        row = get_thread_for_user(thread_id, user_id, db=db)
        return dict(row) if row is not None else None
    finally:
        db.close()


def _posted(user_id: str, thread_id: str, input_id: str) -> dict | None:
    """The stored input's delivery, and the commented rows with their threads as they now stand."""
    db = get_db()
    try:
        row = db.execute(
            "SELECT delivery_state,delivery_error FROM messages WHERE id=? AND thread_id=? AND role='user'",
            (input_id, thread_id),
        ).fetchone()
        targets = [target for (target,) in db.execute(
            "SELECT DISTINCT target_message_id FROM chat_comments WHERE thread_id=? AND user_message_id=?",
            (thread_id, input_id),
        )]
    finally:
        db.close()
    if row is None:
        return None
    return {'message_id': input_id, 'delivery_state': row[0], 'delivery_error': row[1],
            **(_threads(user_id, thread_id, targets) or {'messages': []})}


async def _admit(start) -> None:
    """Answer once the comment is stored, not once its delivery is started.

    The send runs as a retained task, as the WebSocket path runs its sends: its drain count
    is its own and lasts until delivery settles, so a restart drain still waits for it. A
    refusal before the row is stored raises here, so the box keeps its text and the reason. A
    failure after it is logged; the comment's thread shows its delivery state and Retry.
    A failure before it is stored is the route's answer, so the task ends without it and the
    task observer logs nothing for what the person is told.
    """
    from ws.ingress import track_background_task

    admitted: asyncio.Future = asyncio.get_running_loop().create_future()

    async def on_admitted(_queued) -> None:
        if not admitted.done():
            admitted.set_result(None)

    before_stored: list[Exception] = []

    async def run() -> None:
        try:
            await start(on_admitted)
        except Exception as exc:
            if not admitted.done():
                before_stored.append(exc)
            elif isinstance(exc, SendRejected):
                logger.warning('Comment delivery rejected after it was stored: {}', exc.detail)
            else:
                raise

    task = asyncio.create_task(run())
    track_background_task(task)
    await asyncio.wait({task, admitted}, return_when=asyncio.FIRST_COMPLETED)
    if before_stored:
        raise before_stored[0]  # a refusal, or any failure, before the input was stored


@router.post('/threads/{thread_id}/chat-comments')
async def post_chat_comment(thread_id: str, body: PostRequest, user: dict = Depends(require_user_header_only)):
    """Post a comment, or a reply in a comment thread, as the thread's next input.

    It is admitted like any input, so the agent's Turn takes it in as before, but it is
    no chat message: its broadcast reaches chat clients as a `chat_comments_changed`
    notice (infra/send_broadcast.py), and chat never draws its row. The response is the
    box's whole answer. A subagent pane posts to the child thread the same way.

    How the post went is one health event read off this answer, so no refusal site can go
    uncounted. A chat that does not exist is not recorded: like a document's 401, that is
    not a post the server refused.
    """
    try:
        answer = await _post_chat_comment(thread_id, body, user)
    except HTTPException as exc:
        if exc.status_code != 404:
            await _record_post(thread_id, body, _posted_result(exc))
        raise
    except Exception:
        await _record_post(thread_id, body, "server_error")
        raise
    await _record_post(thread_id, body, _posted_result(answer))
    return answer


def _posted_result(answer) -> str:
    """How an endpoint's answer reads as a health result: taken, refused, or the server failed."""
    status = getattr(answer, "status_code", 200)
    return "server_error" if status >= 500 else ("refused" if status >= 400 else "ok")


async def _record_post(thread_id: str, body: PostRequest, result: str) -> None:
    """One health event for this post; the post's own input id is what makes it one fact."""
    await run_in_db(health_records.posted_chat, thread_id, body.retry_of or body.input_id, result)


async def _post_chat_comment(thread_id: str, body: PostRequest, user: dict) -> dict:
    thread_row = await run_in_db(_owned_thread, user['id'], thread_id)
    if thread_row is None:
        raise HTTPException(404, 'chat_not_found')
    from infra.execution_class import is_subagent
    from infra.send_service import send_thread_input

    subagent = is_subagent(thread_row)
    if body.retry_of:
        return await _retry(user['id'], thread_id, body.retry_of)
    input_id = body.input_id.strip()
    if not input_id or body.comment is None:
        raise _failed(400, 'comment_missing')
    metadata: dict = {'reply_context': {'comments': [body.comment]}}
    if body.viewing_document is not None:
        metadata['viewing_document'] = body.viewing_document
    try:
        await _admit(lambda on_admitted: send_thread_input(
            thread_id, thread_row, '',
            user=user, metadata=metadata, human_origin=True, input_id=input_id,
            native_mode='delegation' if subagent else 'event',
            touch_thread_on_insert=True, trim_content=False,
            reasoning_effort=None if subagent else (body.reasoning_effort or thread_row.get('reasoning_effort')),
            on_admitted=on_admitted,
        ))
    except SendRejected as exc:
        # Stored, then not delivered: the comment is in its thread with that failure and Retry,
        # so the box closes on it rather than offering a second post of the same text.
        stored = exc.input_undeliverable and await run_read(lambda: _posted(user['id'], thread_id, input_id))
        if not stored:
            raise _refused(exc) from exc
        return stored
    result = await run_read(lambda: _posted(user['id'], thread_id, input_id))
    if result is None:
        raise _failed(500, 'comment_not_stored')
    return result


async def _retry(user_id: str, thread_id: str, message_id: str) -> dict:
    """Retry an ended comment through chat's own Retry, and answer with the comment in its place.

    Chat's Retry owns the copy's id, follows earlier copies and handles a double press, so a
    comment and a chat message retry the same way; a comment's copy stays out of chat. A comment
    already delivered or cancelled, say from another device, is no failure: the answer is the
    comment as it stands, and its thread shows that state.
    """
    from api.thread_inbox_actions import retry_thread_delivery_now

    if not await run_read(lambda: _is_comment_input(thread_id, message_id)):
        raise _failed(409, 'comment_not_retryable')
    try:
        retried = await retry_thread_delivery_now(thread_id, message_id, user_id)
    except HTTPException as exc:
        # Only a comment that settled stands; any other refusal, such as a chat that can't take
        # input now, is the Retry's failure and says why, by the same codes a post's refusal uses.
        if exc.status_code != 409 or not await run_read(lambda: _settled(thread_id, message_id)):
            refusal = exc.__cause__
            raise (_refused(refusal) if isinstance(refusal, SendRejected)
                   else _failed(exc.status_code, 'comment_not_sent')) from exc
        retried = {}
    # A queued comment is driven in place, an ended one gets its copy, and a delivered or cancelled one stands.
    copy = retried.get('revived_message_id') or message_id
    result = await run_read(lambda: _posted(user_id, thread_id, copy))
    if result is None:
        raise _failed(500, 'comment_not_stored')
    return result


class ViewRequest(BaseModel):
    assistant_message_id: str


def _stamp(user_id: str, thread_id: str, message_id: str, cid: str, assistant_message_id: str) -> bool:
    db = get_db()
    try:
        with write_transaction(db, scope="chat_comment_view"):
            if not owns_thread(thread_id, user_id, db=db):
                return False
            row = db.execute(
                "SELECT metadata FROM messages WHERE id=? AND thread_id=? AND role='user'",
                (message_id, thread_id),
            ).fetchone()
            if row is None or not has_comment_cid(row[0], cid):
                return False
            # Only the answer the person opened can advance the stamp.
            db.execute(
                "INSERT INTO chat_comment_views "
                "SELECT ?, ?, ?, answered_at FROM chat_comment_answers "
                "WHERE thread_id=? AND user_message_id=? AND cid=? AND assistant_message_id=? "
                "ON CONFLICT(user_message_id, cid, user_id) DO UPDATE SET seen_at=MAX(seen_at, excluded.seen_at)",
                (user_id, message_id, cid, thread_id, message_id, cid, assistant_message_id),
            )
            return True
    finally:
        db.close()


@router.post("/threads/{thread_id}/messages/{message_id}/comments/{cid}/viewed")
async def mark_chat_comment_viewed(
    thread_id: str, message_id: str, cid: str, body: ViewRequest, user: dict = Depends(require_user_header_only),
):
    if not await run_in_db(_stamp, user["id"], thread_id, message_id, cid, body.assistant_message_id):
        raise HTTPException(404, "Comment not found")
    return {"cid": cid}
