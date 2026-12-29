"""The one writer for a comment's resolve, acknowledge and re-open, and the note its agent author gets."""

from __future__ import annotations

import logging
from functools import partial
from pathlib import Path
from typing import Any

from doceditor import comment_acks, comment_notifications, feedback_comments
from doceditor import comments as store
from doceditor.comment_action_errors import CommentActionError
from doceditor.comment_feedback_transitions import reopen_queues_feedback
from doceditor.note_names import actor_name, document_name
from infra import app_loop
from infra.passive_changes import append_thread_context_note
from infra.write_effects import after_commit
from registry import models as registry_models

log = logging.getLogger(__name__)


def _transitions(before: dict[str, Any], patch: dict[str, Any], *, by_user: bool, acknowledged: bool) -> list[str]:
    verbs = []
    if patch.get("resolved") is True and not before.get("resolved"):
        verbs.append("resolved")
    if acknowledged and "resolved" not in verbs:
        verbs.append("acknowledged")
    if patch.get("resolved") is False and before.get("resolved"):
        if not (by_user and reopen_queues_feedback(before)):
            verbs.append("re-opened")
    return verbs


def _acknowledge(connection, before: dict[str, Any], acknowledged: bool, *,
                 actor_thread_id: str | None, user_name: str | None) -> bool:
    """Record or take back the actor's acknowledgement of the comment's thread; True when it changed."""
    root_id = str(before.get("parent_id") or before["id"])
    actor = actor_thread_id or comment_acks.PERSON
    changed = comment_acks.record(
        connection, root_id, actor, actor_name(connection, actor_thread_id, user_name), acknowledged)
    if changed:
        comment_notifications.announce_after_commit(connection, before["artifact_id"])
    return changed


def _everyone_acknowledged(connection, root: dict[str, Any]) -> bool:
    """Everyone in the thread has acknowledged it; an open suggestion is decided, never resolved this way."""
    if root.get("resolved") or (root.get("replacement") is not None and not root.get("decision")):
        return False
    return feedback_comments.agreed(connection, str(root["id"]))


def _completed_root(connection, before: dict[str, Any]) -> dict[str, Any] | None:
    """The thread's root when everyone in it has now acknowledged it, so it resolves."""
    root = before if not before.get("parent_id") else store.get_comment(str(before["parent_id"]), db=connection)
    return root if root is not None and _everyone_acknowledged(connection, root) else None


def resolve_after_leave(connection, root_id: str, agent_id: str) -> None:
    """An agent left the thread: resolve it if everyone still in it has acknowledged it.

    Agreement is settled only where its inputs change: an acknowledgement given or taken back
    (``update_comment``), a participant leaving (here), and a new reply, tag or re-asked
    acknowledgement (``comments.reopen_unless_agreed`` re-opens a thread that closed on agreement).
    """
    root = store.get_comment(root_id, db=connection)
    if root is not None and _everyone_acknowledged(connection, root):
        update_comment(connection, root_id, {"resolved": True, "closed_by_agreement": True}, actor_thread_id=agent_id)


_MOVE = ('from_off', 'to_off', 'anchor_text')


def _document_now(connection, artifact_id: str) -> tuple[str | None, Any]:
    """The document's text, None when it can't be read, and its open entry when it is open."""
    from doceditor.doc_text import read_doc_text
    from doceditor.live_tools import find_live

    path = (registry_models.get_artifact(artifact_id, db=connection) or {}).get('path')
    if not path:
        return None, None
    entry = find_live(Path(path))
    try:
        return (entry.live.snapshot[0] if entry is not None else read_doc_text(path)), entry
    except (OSError, ValueError):
        return None, entry


def _fitted(before: dict, fields: dict, text: str | None) -> dict:
    """The patch with its move at a place the document holds; a move that fits none is refused before any write.

    Text typed above the words makes an agent's offsets stale, so words that stand in the document once are taken
    where they stand. A decided suggestion is found by its replacement, not its quote, so it isn't checked here.
    """
    from doceditor import comment_snapshots, quote_anchor

    if text is None or before.get('decision'):
        return fields
    start, end, quote = (fields.get(key, before.get(key)) for key in _MOVE)
    if comment_snapshots.invalid_reason(text, start, end, quote) is None:
        return fields
    if not fields.get('anchor_text'):
        raise CommentActionError('move_unplaced', (
            "Nothing in this call was saved: the document doesn't hold this comment's quote at from_off and to_off. "
            'Send anchor_text with the words to move it to.'))
    try:
        start, end = quote_anchor.resolve_quote(text, quote)
    except quote_anchor.AmbiguousQuote as exc:
        lines = ', '.join(map(str, exc.candidate_lines))
        raise CommentActionError('move_unplaced', (
            'Nothing in this call was saved: anchor_text is in the document more than once '
            f'(line {lines}) and from_off and to_off match none of them. Send longer words that appear once.')) from exc
    except quote_anchor.QuoteNotFound as exc:
        raise CommentActionError('move_unplaced', (
            "Nothing in this call was saved: the document doesn't hold anchor_text. "
            'Read the document again and send words it holds now.')) from exc
    return {**fields, 'from_off': start, 'to_off': end}


def _pair_anchor_patch(connection, before: dict, row: dict, text: str | None, entry) -> dict:
    """Pair an explicit anchor move with the text it actually names, or retain legacy behavior."""
    from doceditor import comment_snapshots, typed_places
    from doceditor.quote_anchor import anchor_context

    reason = (comment_snapshots.invalid_reason(text, row.get('from_off'), row.get('to_off'), row.get('anchor_text'))
              if text is not None else 'read_error')
    snapshot_id = None
    if reason is None:
        snapshot_id = comment_snapshots.intern(connection, text)
        prefix, suffix = anchor_context(text, row['from_off'], row['to_off'], row['anchor_text'])
        connection.execute('UPDATE doc_comments SET anchor_prefix=?,anchor_suffix=? WHERE id=?',
                           (prefix, suffix, row['id']))
    connection.execute('UPDATE doc_comments SET snapshot_id=? WHERE id=?', (snapshot_id, row['id']))
    typed_places.drop(connection, [row['id']])
    comment_snapshots.collect_candidates(connection, [before.get('snapshot_id')])
    moved = store.get_comment(row['id'], db=connection)
    if entry is not None:
        count = connection.execute('SELECT anchor_moves FROM doc_comments WHERE id=?', (row['id'],)).fetchone()[0]
        after_commit(connection, partial(_follow_on_page, entry.live, moved, count))
    return moved


def _follow_on_page(live, row: dict, count: int) -> None:
    """Hand a committed move, the comment's ``count``-th, to the loop that owns the open document's ranges."""
    from doceditor.live_comments import follow_move

    try:
        app_loop.submit(follow_move(live, row, count))
    except app_loop.AppLoopUnavailable:
        # The app is stopping, so the open document is going away; the stored row holds the move.
        log.info("comment %s moved while the app was stopping; its stored place stands", row["id"])


def update_comment(
    connection, comment_id: str, patch: dict[str, Any], *,
    actor_thread_id: str | None = None, user_name: str | None = None,
) -> dict[str, Any] | None:
    """Write a comment patch and tell an agent author about a state change someone else made.

    ``acked`` is the actor's own acknowledgement of the whole thread (the person when
    ``actor_thread_id`` is None). The one that completes the thread resolves it here, through this
    same resolve, even while a reply waits in its writer line: that reply re-opens it when it posts
    (``comments.create_with_status``). An author it resolves for hears only that it was resolved.
    The before-state is read in the caller's transaction, so the verb always names a
    change that happened. A user's re-open that already queues feedback, and a decision (written by
    ``comment_actions``), send no note. A move the document has no place for raises ``CommentActionError``
    before anything is written.
    """
    before = store.get_comment(comment_id, db=connection)
    if before is None:
        return None
    fields = {key: value for key, value in patch.items() if key != "acked"}
    moves = not before.get('parent_id') and not before.get('review') and fields.keys() & set(_MOVE)
    if moves:
        text, entry = _document_now(connection, before['artifact_id'])
        fields = _fitted(before, fields, text)
    row = store.update(comment_id, fields, moved=bool(moves), db=connection) if fields else before
    if row is None:
        return None
    if moves:
        row = _pair_anchor_patch(connection, before, row, text, entry)
    acknowledged = "acked" in patch and _acknowledge(
        connection, before, bool(patch["acked"]), actor_thread_id=actor_thread_id, user_name=user_name)
    if acknowledged and not patch["acked"]:
        store.reopen_unless_agreed(connection, str(before.get("parent_id") or before["id"]))
    if acknowledged:
        row = store.get_comment(comment_id, db=connection)
    if actor_thread_id and patch.get("resolved") is True and not before.get("resolved"):
        from doceditor import feedback_answered
        from doceditor.comment_recipients import reset_action
        reset_action(connection, before, actor_thread_id)
        feedback_answered.mark_thread(connection, comment_id, actor_thread_id)
    agreed = acknowledged and bool(patch["acked"])
    root = _completed_root(connection, before) if agreed else None
    told_resolved = root is not None and root.get("author_thread_id") == before.get("author_thread_id")
    _note_author(connection, before, patch, actor_thread_id=actor_thread_id, user_name=user_name,
                 acknowledged=agreed and not told_resolved)
    if root is not None:
        resolved = update_comment(connection, str(root["id"]), {"resolved": True, "closed_by_agreement": True},
                                  actor_thread_id=actor_thread_id, user_name=user_name)
        if root["id"] == comment_id:
            row = resolved
    return row


def _note_author(connection, before: dict[str, Any], patch: dict[str, Any], *,
                 actor_thread_id: str | None, user_name: str | None, acknowledged: bool) -> None:
    author = before.get("author_thread_id")
    if before.get("author_kind") != "agent" or not author or author == actor_thread_id:
        return
    artifact = registry_models.get_artifact(before["artifact_id"], db=connection)
    name = document_name(artifact)
    verbs = _transitions(before, patch, by_user=actor_thread_id is None, acknowledged=acknowledged)
    for verb in verbs:
        append_thread_context_note(
            connection, thread_id=str(author),
            summary=f"{actor_name(connection, actor_thread_id, user_name)} {verb} your comment on {name}.",
            details={"comment_id": before["id"], "artifact_id": before["artifact_id"]},
            actor_thread_id=actor_thread_id,
        )
