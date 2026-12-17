"""Keep the files a message the person is shown links.

A file named in words the person was shown is kept, so the nightly cleanup never
removes a document they were handed to read. The mark goes in the transaction
that writes the message, so no window leaves a shown message without its keep.
"""

from __future__ import annotations

import json
import logging
import sqlite3

from infra.chat_comment_answers import VISIBLE_CONTENT, VISIBLE_CONTENT_JOIN, reaches_the_person
from registry.keep_store import write_keep
from registry.path_cards import targets

log = logging.getLogger(__name__)


def keep_linked_documents(db: sqlite3.Connection, thread_id: str, message_id: str) -> None:
    """Keep every file ``message_id`` links, in the caller's transaction.

    Call it where a row becomes a message to the person, after ``place_answers``
    has saved what chat draws. The text read here is that chat text
    (``infra.chat_comment_answers.VISIBLE_CONTENT``), so a file named only inside
    a placed answer is not kept: the answer moved to its comment thread.

    Three things keep nothing: a row that is not an assistant message, words the
    person is not shown (``reaches_the_person``), and text naming no file. That
    last check is pure, and the resolve behind it is the only filesystem work
    this makes, so an ordinary message costs no stat at all.

    Nothing here is allowed to fail the message that carries it: a mark that fails
    is logged and lost (``registry.keep_store._keep_safely`` does the same for a
    comment and a review ask), and so is the resolve behind it, because resolving
    links stats and resolves paths and an ``OSError`` there is the hook's to absorb,
    not the person's message to lose.
    """
    from core.attention_notice import _linked_documents

    row = db.execute(
        f"SELECT m.role, m.metadata, {VISIBLE_CONTENT} AS text "
        f"FROM messages AS m {VISIBLE_CONTENT_JOIN} WHERE m.id=? AND m.thread_id=?",
        (message_id, thread_id),
    ).fetchone()
    if row is None or row["role"] != "assistant":
        return
    try:
        metadata = json.loads(row["metadata"] or "{}")
    except ValueError:
        metadata = {}
    if not reaches_the_person(db, metadata):
        return
    try:
        text = row["text"] or ""
        if not targets(text):
            return
        thread = db.execute(
            "SELECT user_id, project_id FROM threads WHERE id=?", (thread_id,),
        ).fetchone()
        if thread is None:
            return
        for path in _linked_documents(db, text, str(thread["user_id"]), thread["project_id"]):
            try:
                write_keep(path, kind="shown", by_id=None, source="message", db=db)
            except Exception:
                log.exception("Keep mark not written for a document linked in message %s", message_id)
    except Exception:
        log.exception("Files linked in message %s are not kept: resolving the links failed", message_id)
