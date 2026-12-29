"""The order every accept keeps: its receipt, then the document's text, then its decisions.

A database that can't take the receipt stops the accept before the document changes. When the decision can't be
saved after the text landed, or the server stops there, the receipt is still stored, so the next accept finds the
text in place and only records the decision (``comment_actions.already_applied``).
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import uuid
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from doceditor import suggestion_history
from doceditor.comment_action_errors import CommentActionError
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db, run_off_db
from infra.failure_reference import new_error_reference

log = logging.getLogger(__name__)


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@contextmanager
def refused_when_unsaved(kind: str, ids: list[str], *, several: bool):
    """Turn a database failure into the retry the person sees, with the reference its log line carries.

    ``unavailable``: the receipt was refused and this accept changed nothing. ``unrecorded``: the text is in the
    document and the next accept records it.
    """
    try:
        yield
    except (sqlite3.Error, suggestion_history.ReceiptMoved) as exc:
        raise _try_again(kind, ids, several, exc) from exc


def _try_again(kind: str, ids: list[str], several: bool, exc: Exception) -> CommentActionError:
    reference = new_error_reference()
    log.warning("Accepting suggestions %s stopped (%s, reference %s): %s", ids, kind, reference, exc)
    what = "the suggestions" if several else "this suggestion"
    return CommentActionError(kind, f"Couldn’t accept {what}. Try again. Reference: {reference}")


class AcceptReceipt:
    """The receipt of one accept over ``rows``; a write that runs again on newer text replaces it."""

    def __init__(self, artifact_id: str, rows: list[dict[str, Any]], *, several: bool):
        self.artifact_id = artifact_id
        self.named_before = {row["id"]: row.get("decision_event_id") for row in rows}
        self.several = several
        self.new_id = uuid.uuid4().hex
        self.event_id: str | None = None
        self._ids: list[str] = []
        self._before = self._after = ""

    async def store(self, before_text: str, after_text: str, ids: list[str]) -> None:
        """Store it for ``ids``, whose text this write puts in; refuses the accept when the database can't take it.

        Also refused when another accept got there first: a cancelled one's live write goes on without its lock.
        """
        before, after = text_hash(before_text), text_hash(after_text)

        def change(db: sqlite3.Connection) -> None:
            if self.event_id:
                self._take_back(db)
            suggestion_history.start_accept(db, self.new_id, self.artifact_id,
                                            {row_id: self.named_before[row_id] for row_id in ids}, before, after)

        with refused_when_unsaved("unavailable", ids, several=self.several):
            await run_in_db(_write, "start_suggestion_accept", change)
        self.event_id, self._ids, self._before, self._after = self.new_id, ids, before, after

    def _take_back(self, db: sqlite3.Connection) -> None:
        suggestion_history.withdraw_accept(db, self.new_id, {row_id: self.named_before[row_id] for row_id in self._ids})

    async def withdraw_unwritten(self, path: str) -> bool:
        """After a failed write: take the receipt back if the file is still as it was, and say whether its text is in.

        Best effort. A receipt left here is judged against the document by the next accept.
        """
        if self.event_id is None:
            return False
        try:
            written = hashlib.sha256(await run_off_db(Path(path).read_bytes)).hexdigest()
            if written != self._before:
                return written == self._after
        except FileNotFoundError:
            pass  # Nothing was written to a document that is gone.
        except OSError as exc:
            log.warning("The receipt of a refused accept stays (event %s): %s", self.event_id, exc)
            return False
        try:
            await run_in_db(_write, "withdraw_suggestion_accept", self._take_back)
        except sqlite3.Error as exc:
            log.warning("The receipt of a refused accept stays (event %s): %s", self.event_id, exc)
        return False


def _write(scope: str, change: Callable[[sqlite3.Connection], None]) -> None:
    db = get_db()
    try:
        with write_transaction(db, scope=scope) as connection:
            change(connection)
    finally:
        db.close()


async def write_file(
    artifact: dict[str, Any], rows: list[dict[str, Any]], source: str, text: str,
    write: Callable[[str, str], Awaitable[dict[str, Any] | None]], *, several: bool,
) -> tuple[str | None, dict[str, Any] | None]:
    """Write ``rows``' accepted ``text`` over ``source`` under a receipt; returns its event and the writer's answer.

    ``write`` takes the text and the hash of the text it replaces.
    """
    receipt = AcceptReceipt(artifact["id"], rows, several=several)
    ids = [row["id"] for row in rows]
    await receipt.store(source, text, ids)
    try:
        return receipt.event_id, await write(text, text_hash(source))
    except Exception as exc:
        landed = await receipt.withdraw_unwritten(artifact["path"])
        if isinstance(exc, sqlite3.Error):
            raise _try_again("unrecorded" if landed else "unavailable", ids, several, exc) from exc
        raise


def rejecting(rows: list[dict[str, Any]]) -> suggestion_history.Accept:
    """What rejecting ``rows`` settles: nothing. An accept that stopped may have left their text in the document."""
    return suggestion_history.Accept(uuid.uuid4().hex, kept={
        row["id"]: row["decision_event_id"] for row in rows if row.get("_unfinished_accept")})


def settling(
    rows: list[dict[str, Any]], decided: list[str], event_id: str | None, *, undoable: bool,
) -> suggestion_history.Accept:
    """What the write that records these decisions settles.

    Finishing an earlier accept leaves no undo: no receipt holds the text before both.
    """
    chosen = set(decided)
    earlier = {row["decision_event_id"] for row in rows if row["id"] in chosen and row.get("_unfinished_accept")}
    return suggestion_history.Accept(
        event_id or uuid.uuid4().hex, undoable=undoable and event_id is not None and not earlier, earlier=tuple(earlier))
