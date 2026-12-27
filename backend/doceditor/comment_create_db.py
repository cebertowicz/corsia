"""Canonical DB create/feedback transaction for validated comment adapters."""
from __future__ import annotations

from dataclasses import dataclass, field

from doceditor import comments, comment_recipients, comment_snapshots, diagram_pins, doc_images, feedback_batch_core, feedback_batches, image_regions, live_events, review_feedback, review_lifecycle, writer_line
from doceditor.comment_action_errors import CommentSelectionChanged, diagram_changed, not_active_message
from doceditor.comment_creation import Anchor, CreateReceipt, kept_anchor, kept_sides
from doceditor.comments import CommentAccessDenied, CommentTargetMoved  # storage raises the first too, for a reply's parent
from doceditor.comment_visibility import as_shown
from doceditor.doc_text import read_doc_text
from doceditor.quote_anchor import anchor_context, resolve_quote
from doceditor.suggestion_overlap import check_agent_suggestion_fits
from infra.auth import may_access_artifact
from infra.database import get_db, write_transaction
from infra.write_effects import after_commit
from registry import models as registry_models, service as registry_service


@dataclass(frozen=True)
class CommentInput:
    artifact_id: str | None
    path: str | None
    body: str
    author: str
    author_kind: str
    user_id: str
    author_thread_id: str | None = None
    parent_id: str | None = None
    review: bool = False
    replacement: str | None = None
    insert_after: bool = False
    quote: str | None = None
    near: str | None = None
    start: int | None = None
    end: int | None = None
    browser: bool = False
    live_capture: bool = False
    # The 32-character sides a person's kept draft holds of its passage; with both, a post with no capture held is
    # placed where its quote still has exactly those sides (`kept_place`), or refused.
    kept_prefix: str | None = None
    kept_suffix: str | None = None
    registration: dict | None = None
    submit: bool = False
    review_request_id: str | None = None
    # A checked (x, y, w, h) in fractions of the image (DCOL-FR13.3).
    region: tuple[float, float, float, float] | None = None
    # Source used to draw the diagram the person placed the pin on.
    diagram_source: str | None = None
    # An agent comment is always immediate (the batch layer enforces it); a person's caller names the lane.
    delivery_policy: str = feedback_batch_core.IMMEDIATE
    tagged_agent_ids: list[str] = field(default_factory=list)
    tagged_agent_mentions: list[dict] = field(default_factory=list)
    # An agent's ask for the person on this comment, who is the account in user_id; only agent paths set it.
    tag_person: bool = False
    viewing_thread_id: str | None = None
    # The model a side or review run names for itself (``comment_visibility.run_reader``).
    reader: dict | None = None


def _anchor(request: CommentInput, anchor: Anchor | None, duplicate: dict | None) -> tuple:
    if duplicate is not None:
        return (duplicate["anchor_text"], duplicate["from_off"], duplicate["to_off"],
                duplicate["anchor_prefix"], duplicate["anchor_suffix"], None, None)
    if anchor is not None:
        return anchor.quote, anchor.start, anchor.end, anchor.prefix, anchor.suffix, anchor.text, None
    if kept_sides(request):
        # Sent again from a kept draft: no capture is held, so its quote is found by its sides in the file.
        try:
            text = read_doc_text(request.path)
        except (OSError, ValueError):
            return request.quote, request.start, request.end, None, None, None, 'read_error'
        placed = kept_anchor(text, request)
        return placed.quote, placed.start, placed.end, placed.prefix, placed.suffix, placed.text, None
    if request.live_capture:
        raise CommentSelectionChanged("The live document closed. Reopen it; your draft is kept.")
    if request.parent_id or request.review or not request.quote:
        return request.quote, request.start, request.end, None, None, None, None
    if request.browser:
        try:
            text = read_doc_text(request.path)
            reason = comment_snapshots.invalid_reason(text, request.start, request.end, request.quote)
        except (OSError, ValueError):
            text, reason = None, 'read_error'
        if reason:
            return request.quote, request.start, request.end, None, None, None, reason
        return request.quote, request.start, request.end, *anchor_context(text, request.start, request.end, request.quote), text, None
    text = read_doc_text(request.path)
    start, end = resolve_quote(text, request.quote, request.near)
    if request.region is not None:
        return *doc_images.widen_to_image(text, start, end), text, None
    return request.quote, start, end, *(anchor_context(text, start, end, request.quote) or (None, None)), text, None


def _image(db, request: CommentInput, quote: str | None, start: int | None) -> tuple[str | None, str]:
    """The (image_src, image_rev) a new region comment is placed on.

    A pin on a mermaid diagram names no file: its revision is its block's source (``diagram_pins``).

    An image artifact is its own image; in a document it is the file the
    anchored markdown shows, resolved here and never taken from the client.
    """
    if image_regions.is_image_path(request.path):
        return None, image_regions.image_revision(image_regions.require_image(request.path))
    try:
        revision = diagram_pins.revision(read_doc_text(request.path), start)
    except (OSError, ValueError):
        revision = None
    if revision is not None:
        if request.browser and (request.diagram_source is None or diagram_pins.source_revision(request.diagram_source) != revision):
            raise diagram_changed()
        return None, revision
    if request.artifact_id is not None:
        artifact = registry_models.get_artifact(request.artifact_id, db=db)
        owner = artifact["parent_thread_id"] if artifact else None
    else:
        owner = request.author_thread_id
    bases = image_regions.reader_bases(db, owner)
    image = doc_images.image_file(db, doc_path=request.path, markdown=quote, bases=bases)
    return str(image), image_regions.image_revision(image)


def _record_tags(connection, request: CommentInput, row: dict) -> None:
    """Store a new comment's tags and mentions, and count a tagged post once it commits."""
    comment_recipients.save_tags(connection, row, request.tagged_agent_ids)
    comment_recipients.save_mentions(connection, row, request.tagged_agent_mentions)
    agent_tags = len(set(request.tagged_agent_ids))
    if agent_tags or request.tag_person:
        # tag_count stays what it counted before: agents. A tag of the person is its own fact.
        tags = {"tag_count": agent_tags, "person_tagged": bool(request.tag_person),
                "reply": bool(request.parent_id), "author_kind": request.author_kind}
        after_commit(connection, lambda: live_events.emit("comment_tagged", **tags))
    if request.author_thread_id:
        comment_recipients.reset_action(connection, row, request.author_thread_id)


def _refuse_retired_target(request: CommentInput, connection) -> None:
    """A promote retired the document after the caller's check; its comments live on the successor."""
    if request.artifact_id is not None and registry_models.successor_id(request.artifact_id, db=connection) is not None:
        raise CommentTargetMoved(not_active_message(request.artifact_id))  # the reason an agent's tool shows


def _merge_fork_feedback(connection, request: CommentInput, artifact_id: str | None, feedback: dict) -> None:
    """Fold a submitted review fork's feedback into this comment's receipt.

    A comment that submits the fork is what wakes its owners, so the wake-ups and the
    still-undelivered batches it caused are reported once, on this receipt.
    """
    if request.review_request_id is None or not request.submit:
        return
    woken, undelivered = review_feedback.submit_fork_feedback(
        connection, request.review_request_id, request.author_thread_id, artifact_id,
    )
    feedback["woken"].extend(woken)
    known = {batch["id"] for batch in feedback["undelivered_batches"]}
    feedback["undelivered_batches"].extend(
        batch for batch in undelivered if batch["id"] not in known
    )


def _default_owner_first(request: CommentInput, db) -> None:
    """Give a file the registry has never seen the owner its rule names, before the commenter registers it.

    The commenter then joins the file as a subscriber instead of owning a file it only commented on.
    This reads a standards file's workflow from disk, so the caller runs it before its write opens.
    """
    if request.registration is None:
        return
    from infra import config
    from registry.instruction_owners import ensure_owner

    ensure_owner(request.registration["path"], workspace=config.WORKSPACE, db=db)


def create_in_db(request: CommentInput, anchor: Anchor | None, identifier: str, receipt: CreateReceipt):
    """The commit receipt belongs to the outer transaction that creates row and feedback."""
    db = get_db()
    try:
        if request.artifact_id is not None:
            artifact = registry_models.get_artifact(request.artifact_id, db=db)
            if artifact is None or not may_access_artifact(artifact['parent_thread_id'], request.user_id, db=db):
                raise CommentAccessDenied('Artifact not found')
        duplicate = comments.get_comment(identifier, db=db)
        quote, start, end, prefix, suffix, source_text, invalid = _anchor(request, anchor, duplicate)
        image_src = image_rev = None
        if request.region is not None and duplicate is None:
            image_src, image_rev = _image(db, request, quote, start)
        artifact_id = request.artifact_id
        registered = request.registration is not None
        if (request.author_kind == "agent" and request.replacement is not None and not request.parent_id
                and duplicate is None and artifact_id is not None):
            # Creates of one live document are already serialized by its comment mutex.
            check_agent_suggestion_fits(db, artifact_id, request.path, start, end,
                                        insert_after=request.insert_after, agent_id=request.author_thread_id,
                                        reader=request.reader)
        _default_owner_first(request, db)
        with write_transaction(db, scope="create_document_comment") as connection:
            receipt.bind(connection)
            _refuse_retired_target(request, connection)
            if request.registration is not None:
                artifact_id = registry_service.register_write_strict(
                    request.author_thread_id, request.registration["path"], db=connection,
                )["id"]
            comment_recipients.validate_tags(
                connection, user_id=request.user_id,
                thread_id=request.author_thread_id or request.viewing_thread_id,
                agent_ids=request.tagged_agent_ids,
            )
            comment_recipients.validate_mentions(request.body, request.tagged_agent_ids, request.tagged_agent_mentions)
            row, created = comments.create_with_status(
                artifact_id, body=request.body, author=request.author, author_kind=request.author_kind,
                author_thread_id=request.author_thread_id, parent_id=request.parent_id,
                anchor_text=quote, from_off=start, to_off=end, anchor_prefix=prefix, anchor_suffix=suffix,
                review=request.review, replacement=request.replacement, insert_after=request.insert_after,
                tagged_user_id=request.user_id if request.tag_person else None, client_id=identifier,
                region=request.region, image_rev=image_rev, image_src=image_src, db=connection,
            )
            if not created and request.author_kind == "agent":
                # The id was already used: the answer is that stored comment, so it is one the agent is shown.
                as_shown(connection, row, request.author_thread_id, reader=request.reader, words=True)
            if created:
                # The anchor and the text it was measured against are written in this one
                # transaction; this is the path that knows both.
                comment_snapshots.attach_on_create(connection, str(row["id"]), source_text, invalid)
                _record_tags(connection, request, row)
            if row["parent_id"]:
                # An agent reply made holding the thread's writer turn settles its saved row in this write.
                writer_line.landed(connection, str(row["parent_id"]), request.author_thread_id)
            comment_recipients.tags_for_comments(connection, [row])
            if request.review_request_id is not None:
                review_lifecycle.admit_feedback(
                    connection, request.review_request_id, author_kind=request.author_kind,
                    author_id=request.author_thread_id, artifact_id=artifact_id,
                )
            delivery_policy = (
                feedback_batch_core.person_comment_lane(request.delivery_policy, region=request.region is not None)
                if request.author_kind == "user"
                else request.delivery_policy
            )
            feedback = feedback_batches.record_comment(
                connection,
                row,
                created=created,
                submit=request.submit and request.review_request_id is None,
                delivery_policy=delivery_policy,
            )
            feedback["delivery_policy"] = delivery_policy
            _merge_fork_feedback(connection, request, artifact_id, feedback)
        return row, registered, feedback, created
    except BaseException:
        receipt.failed(identifier, db, artifact_id=request.artifact_id, author=request.author)
        raise
    finally:
        db.close()
