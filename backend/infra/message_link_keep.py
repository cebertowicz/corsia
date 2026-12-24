"""Keep the files a message the person is shown links.

A file named in words the person was shown is kept, so the nightly cleanup never
removes a file they were handed. Whether a message reaches the person is decided
in the transaction that writes it; finding its files on disk and writing their
marks happen once that transaction has committed, so no stat ever holds the
write lock.
"""

from __future__ import annotations

import json
import logging
import sqlite3

from core.file_cleanup_state import failure_category
from infra.chat_comment_answers import VISIBLE_CONTENT, VISIBLE_CONTENT_JOIN, reaches_the_person
from infra.write_effects import after_commit

log = logging.getLogger(__name__)

LINK_VISIBILITY = "_corsia_file_link_shown"
LINK_VISIBILITY_PATH = f"$.{LINK_VISIBILITY}"


def keep_linked_files(db: sqlite3.Connection, thread_id: str, message_id: str) -> None:
    """Keep every file ``message_id`` links, once the caller's transaction commits.

    Call it where a row becomes a message to the person, after ``place_answers``
    has saved what chat draws. The text read here is that chat text
    (``infra.chat_comment_answers.VISIBLE_CONTENT``), so a file named only inside
    a placed answer is not kept: the answer moved to its comment thread.

    Three things keep nothing: a row that is not an assistant message, words the
    person is not shown (``reaches_the_person``), and text naming no file. All
    three are read here, inside the write, from the database and the text alone.
    Everything that touches the disk runs after the commit (``_keep_after_commit``),
    so the write lock's hold never depends on how many names the text holds or
    how fast the disk answers. A rolled-back write keeps nothing.

    Nothing here is allowed to fail the message that carries it: a failure logs
    and costs the keep, never the message.
    """
    from registry.path_cards import targets

    try:
        row = db.execute(
            f"SELECT m.role, m.metadata, m.created_at, {VISIBLE_CONTENT} AS text "
            f"FROM messages AS m {VISIBLE_CONTENT_JOIN} WHERE m.id=? AND m.thread_id=?",
            (message_id, thread_id),
        ).fetchone()
        if row is None or row["role"] != "assistant":
            return
        try:
            metadata = json.loads(row["metadata"] or "{}")
        except ValueError:
            metadata = {}
        text = row["text"] or ""
        if not targets(text):
            return
        shown = reaches_the_person(db, metadata)
        _stamp_visibility(db, message_id, shown)
        if not shown:
            return
        thread = db.execute(
            "SELECT user_id, project_id FROM threads WHERE id=?", (thread_id,),
        ).fetchone()
        if thread is None:
            return
        user_id, project_id = str(thread["user_id"]), thread["project_id"]
        at = str(row["created_at"])
        after_commit(db, lambda: _keep_after_commit(message_id, text, user_id, project_id, at))
    except Exception as error:
        log.error("Files linked in message %s are not kept: %s", message_id, failure_category(error))


def _stamp_visibility(db: sqlite3.Connection, message_id: str, shown: bool) -> None:
    try:
        db.execute(
            "UPDATE messages SET metadata=json_set(COALESCE(metadata,'{}'), ?, json(?)) WHERE id=?",
            (LINK_VISIBILITY_PATH, json.dumps(shown), message_id),
        )
    except sqlite3.Error as error:
        log.error("File-link visibility was not recorded: %s", failure_category(error))


def _keep_after_commit(message_id: str, text: str, user_id: str, project_id: str | None, at: str) -> None:
    """Find the files chat shows as cards under ``text`` and keep each one.

    The cards are the ones ``api.thread_cards.attach_cards`` draws, of every file
    type, found from the same roots (``card_roots``). Finding them reads the disk with no transaction open; the marks are
    then written in one short transaction of their own. One mark that fails is
    logged and does not drop the others.
    """
    from doceditor.document_scope import card_roots
    from infra.database import get_db, write_transaction
    from registry.keep_store import keep_artifact, write_keep
    from registry.path_cards import reference_cards

    db = get_db()
    try:
        origin, bases, fallback = card_roots(project_id, db)
        cards = reference_cards(db, text, bases, user_id, origin=origin, fallback_origin=fallback)
        shown = [card for card in cards if card.get("available")]
        if not shown:
            return
        with write_transaction(db, scope="message_link_keep") as connection:
            for card in shown:
                try:
                    with write_transaction(connection, scope="message_link_keep_one"):
                        if card.get("artifact_id"):
                            keep_artifact(
                                str(card["artifact_id"]), kind="shown", by_id=None,
                                source="message", db=connection, at=at,
                            )
                        else:
                            write_keep(
                                str(card["path"]), kind="shown", by_id=None,
                                source="message", db=connection, at=at,
                            )
                except Exception as error:
                    log.error("Keep mark not written for a file linked in message %s: %s",
                              message_id, failure_category(error))
    except Exception as error:
        log.error("Files linked in message %s are not kept: %s", message_id, failure_category(error))
    finally:
        db.close()
