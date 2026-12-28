"""Putting a failed accept's text back, the way an undone acceptance is put back.

When an accept's text reached the document but saving its acceptance failed, the text from just
before the accept goes back here, so the error the caller gets is true and trying again just works.
The messages live here too: they are what a person is told of this state, on the card and on the
review bar, and ``comment_actions`` raises them.
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from infra.db_async import run_off_db

if TYPE_CHECKING:
    from doceditor.comment_actions import DocumentWriter

log = logging.getLogger(__name__)

# What a caller is told when the text was put back and the accept is an ordinary retry. These are the
# app's existing "try again" sentences, so the error is true: the document holds the text from before.
UNDO_ACCEPTED_MESSAGE = "Couldn’t accept this suggestion. Try again."
UNDO_ACCEPTED_BATCH_MESSAGE = "Couldn’t accept the suggestions. Try again."

# What every card says while an accept's text is in the document and its acceptance is not recorded.
UNRECORDED_MESSAGE = (
    "This change is already in the document, but the suggestion couldn’t be marked as accepted. "
    "Press Reject to close the suggestion. The document won’t change, but the suggestion’s author "
    "will see it as rejected."
)


async def undo_landed_accept(
    artifact: dict[str, Any], project_id: str | None, user_id: str, actor_thread_id: str | None,
    *, before_text: str, after_hash: str, write: DocumentWriter,
) -> bool:
    """Put back the text a failed accept left, only while the document still holds exactly what it left.

    An open document goes back through its lane, which replaces the whole text only while the live
    text still hashes to ``after_hash``; a plain file goes back through the accept's own writer with
    the same expected hash. The write asks for no edit feedback and tells no author anything.
    Returns whether the file reads back holding the text from before: the write registers with the
    app database after its bytes land and that database may be the failing thing, so the read judges,
    not the raise. Both checks hash the file's bytes, as the writer writes them: decoding the file
    could change them (Windows line endings, an invalid byte), and a decoded text hash never matches.
    """
    before_hash = hashlib.sha256(before_text.encode("utf-8")).hexdigest()
    from doceditor.live_tools import find_live
    entry = find_live(Path(artifact["path"]))
    if entry is not None:
        from doceditor.document_scope import UI_THREAD
        from doceditor.live_operation import Operation
        from doceditor.live_publication_record import WriteActor
        actor = WriteActor(actor_thread_id or UI_THREAD, project_id, direct_user=actor_thread_id is None,
                           user_id=user_id, suggestion_accept=True)
        try:
            # Not history_required: the text must go back even when a version cannot be recorded,
            # and an unrecorded put-back is the lane's existing fallback for any write.
            result = await entry.lane.restore(
                Operation("replace", content=before_text, actor=actor, reason="Undo unrecorded suggestion acceptance"),
                after_hash)
        except Exception:
            log.exception("The put-back of an unrecorded acceptance was refused by the live lane")
            return False
        if result.outcome != "landed" or result.text != before_text:
            return False
    else:
        current = await run_off_db(_read_file_bytes, artifact["path"])
        if current is None or hashlib.sha256(current).hexdigest() != after_hash:
            return False
        try:
            await write(artifact["path"], before_text, project_id, "Undo unrecorded suggestion acceptance",
                        after_hash, None, (), suppress_feedback=True)
        except Exception:
            log.exception("The put-back write of an unrecorded acceptance failed; the read below judges it")
    restored = await run_off_db(_read_file_bytes, artifact["path"])
    return restored is not None and hashlib.sha256(restored).hexdigest() == before_hash


def undo_factory(
    artifact: dict[str, Any], project_id: str | None, user_id: str, actor_thread_id: str | None,
    write: DocumentWriter, undo_state: dict[str, str], *, only: str | None = None,
):
    """The put-back callback ``accepting`` runs on a failed accept: it puts the text back once
    ``undo_state`` holds the text just before it, and only when ``only`` — a single accept's id —
    is among the landed ids."""
    async def undo(landed: list[str]) -> bool:
        if (only is not None and only not in landed) or "before" not in undo_state:
            return False
        return await undo_landed_accept(
            artifact, project_id, user_id, actor_thread_id,
            before_text=undo_state["before"], after_hash=undo_state["after"], write=write)
    return undo


def _read_file_bytes(path: str) -> bytes | None:
    """The file's bytes as they lie on disk, or None when it cannot be read; never the live document's."""
    try:
        return Path(path).read_bytes()
    except OSError:
        log.exception("The document file could not be read while putting an acceptance back")
        return None