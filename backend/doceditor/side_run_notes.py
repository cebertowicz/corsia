"""The two passive notes a side run leaves its main run, and the one rule that decides the end note.

The start note is written when the run has really started — the launch callback of
``core.fork_last_send``, for a comment side run and a review copy alike — and the end note in the write
that lets the page go (``doceditor.page_claims``), the one place that knows whether main was told live.
A run that has already ended by the time its start note is written leaves none. Both are journal
notes the main run reads just before its next input; neither wakes anyone. One key per page task (a
review copy: per page) keeps the newest note replacing an unread older one. The end note follows one
rule: it is written only when this run's start note is in the journal and main did not hear the end
live, so a run that never started leaves nothing and a run restarted after a crash is still ended. A comment
run refused at its launch after its start note is said not to have started, while someone still waits there.

The journal writer is the platform's one passive-note writer, ``infra.passive_changes.
append_thread_context_note``; there is no second writer, note kind, table or delivery path here. Notes
are written without an ``actor_thread_id``: the side run and its main run are the same thread, and a
note acted by the reading thread is the one change that thread never reads.
"""

from __future__ import annotations

import json
import logging
import sqlite3

logger = logging.getLogger(__name__)


def start_comment_note(fork_id: str) -> None:
    """A comment run's start note, in its own write at the launch point: a run that could not start as an
    exact copy never reaches it, so it leaves none. The write is one insert, once per run; a failure to
    tell main is logged, never raised into the run (``record_step``'s contract)."""
    from doceditor.side_run_scope import page_key, page_of, working_dir_of
    from infra.database import get_db, write_transaction

    db = get_db()
    try:
        page = page_of(db, fork_id)
        if page is None:
            return
        thread_id, node_id = str(page["thread_id"]), str(page["node_id"])
        path = page_key(page, working_dir_of(db, thread_id))[1]
        with write_transaction(db, scope="comment_side_run_note") as connection:
            if page_of(connection, fork_id) is None:
                return  # it ended before this write took the lock, so no end note would follow
            if start_note_exists(connection, thread_id, fork_id, str(page["claimed_at"])):
                return  # a warm retry can fire the launch point twice; the run's one note stays one
            write_start_note(
                connection, thread_id=thread_id, fork_id=fork_id,
                path=path, node_id=node_id,
                page=str(page["doc"]), who=batch_author(connection, node_id, fork_id), why="commented there",
            )
    except Exception:
        logger.exception("side run start note failed fork_id=%s", fork_id)
    finally:
        db.close()


def start_review_note(request_id: str) -> None:
    """A review copy's start note, in its own write at the fork's real launch — the same launch point a
    comment side run's start note hooks. A review whose fork never launched reaches nothing here, so it
    leaves no note. A failure to tell main is logged, never raised into the run."""
    from doceditor.review_requests import requester_name
    from infra.database import get_db, write_transaction
    from plans import public

    db = get_db()
    try:
        with write_transaction(db, scope="artifact_review_note") as connection:
            row = connection.execute(
                "SELECT state, state_changed_at, fork_id, reviewer_thread_id, artifact_id, requester_kind, "
                "requester_id FROM doc_review_requests WHERE id=?", (request_id,),
            ).fetchone()
            if row is None or row["state"] != "forked" or not row["fork_id"]:
                return  # it ended before this write took the lock, so no end note would follow
            thread_id = str(row["reviewer_thread_id"])
            artifact_id = str(row["artifact_id"])
            if start_note_exists(connection, thread_id, str(row["fork_id"]), str(row["state_changed_at"])):
                return  # a retry, warm or cold, can fire the launch point again; the run's one note stays one
            write_start_note(
                connection, thread_id=thread_id, fork_id=str(row["fork_id"]), path=artifact_id,
                page=public.artifact_name(connection, artifact_id),
                who=requester_name(connection, row) or "the requester", why="asked you for a review",
            )
    except Exception:
        logger.exception("review start note failed request_id=%s", request_id)
    finally:
        db.close()


def start_note_exists(db: sqlite3.Connection, thread_id: str, run_id: str, since: str) -> bool:
    """Whether this run's start note is in the journal — the end note's condition that survives a restart.

    Bounded by the run's own start (``since``), the walk reads the thread's rows newest-first by seq
    and stops at the first row older than it; the run's id is read from the note's details, which the digest's collapse key ignores.
    """
    for row in db.execute(
        "SELECT created_at, details_json FROM context_change_journal "
        "WHERE object_kind='thread_context' AND object_id=? ORDER BY seq DESC",
        (thread_id,),
    ):
        if row["created_at"] < since:
            break  # older than the run's start: no note of this run lies below it
        details = _details_of(row["details_json"])
        if details is not None and details.get("run") == run_id:
            return True
    return False


def _details_of(details_json: str | None) -> dict | None:
    """A journal note's details as a dict, or None when absent or not valid JSON."""
    if not details_json:
        return None
    try:
        parsed = json.loads(details_json)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def write_start_note(db, *, thread_id: str, fork_id: str, path: str, page: str, who: str, why: str,
                     node_id: str | None = None) -> None:
    """The start note: the page, who started the run, and the run's id for the end note's lookup.

    ``path`` is the page's key (a doc_path value, or an artifact id), ``node_id`` the page task for a
    comment run and None for a review copy, whose notes are keyed by the page alone.
    """
    from infra.passive_changes import append_thread_context_note
    from prompts.comment_side_run import SIDE_RUN_STARTED

    append_thread_context_note(
        db, thread_id=thread_id,
        summary=SIDE_RUN_STARTED.format(page=page, who=who, why=why),
        details=_details(fork_id, path, node_id),
    )


def write_end_note(db, *, thread_id: str, fork_id: str, path: str, page: str, node_id: str | None = None,
                   told: bool = False, since: str, still_waiting: str | None = None) -> None:
    """The end note, under the one rule: only when this run's start note is in the journal and main did
    not hear the end live (``told``). Called inside the write that lets the page go, so it is one insert
    in a write that already happens. A run that never started has no start note, so it leaves no end
    note either; one refused at its launch has, and with ``still_waiting``, who waits there, says so."""
    if told or not start_note_exists(db, thread_id, fork_id, since):
        return
    from infra.passive_changes import append_thread_context_note
    from prompts.comment_side_run import SIDE_RUN_ENDED, SIDE_RUN_NOT_STARTED

    append_thread_context_note(
        db, thread_id=thread_id,
        summary=(SIDE_RUN_ENDED.format(page=page) if still_waiting is None else
                 SIDE_RUN_NOT_STARTED.format(page=page, who=still_waiting)),
        details=_details(fork_id, path, node_id),
    )


def write_review_end_note(db, request, *, told: bool) -> None:
    """A review copy's end note, keyed by its page's artifact as its start note was. ``request`` is the
    request as it stood while the copy ran, so its state's time is the copy's launch: a request can wait
    on its page task long before that."""
    from plans import public

    artifact_id = str(request["artifact_id"])
    write_end_note(db, thread_id=str(request["reviewer_thread_id"]), fork_id=str(request["fork_id"]),
                   path=artifact_id, page=public.artifact_name(db, artifact_id), told=told,
                   since=str(request["state_changed_at"]))


def write_comment_end_note(db, fork_id: str, *, thread_id: str, node_id: str, page: str, told: bool, since: str,
                           not_started: bool = False) -> None:
    """A comment run's end note in the write that lets the page go, keyed by the page exactly as its
    start note was: the same page key, the page task, and the run's id. ``not_started``: its launch was refused."""
    from doceditor.side_run_scope import page_key, page_of, working_dir_of

    page_row = page_of(db, fork_id)
    if page_row is None:
        return  # the claim is gone between the release's read and here: nothing to key the note by
    write_end_note(db, thread_id=thread_id, fork_id=fork_id,
                   path=page_key(page_row, working_dir_of(db, thread_id))[1],
                   page=page, node_id=node_id, told=told, since=since,
                   still_waiting=still_waiting(db, node_id) if not_started else None)


def still_waiting(db, node_id: str) -> str | None:
    """Who the page task still owes, the one waiting longest; None when it is settled or owes nothing. Read from
    what is owed, not what the run was given: its unchecked edits are no longer its own when it ends."""
    from doceditor import feedback_answered, page_breaks

    owed = [] if page_breaks.settled(db, node_id) else feedback_answered.owed_batches(db, node_id)
    if not owed:
        return None
    return _author(db, db.execute(
        "SELECT author_kind, author_id FROM doc_feedback_batches WHERE id IN ({}) "
        "ORDER BY created_at, id LIMIT 1".format(",".join("?" for _ in owed)), owed).fetchone())


def _details(fork_id: str, path: str, node_id: str | None) -> dict:
    details = {"path": path, "run": fork_id}
    if node_id is not None:
        details["node_id"] = node_id
    return details


def batch_author(db, node_id: str, fork_id: str) -> str:
    """Who started a comment run: the author of the oldest batch it was given. Read through the page task:
    a run starts once the delivery that linked its batches to it has committed."""
    return _author(db, db.execute(
        "SELECT author_kind, author_id FROM doc_feedback_batches WHERE delivered_node_id=? AND given_run=? "
        "ORDER BY created_at, id LIMIT 1", (node_id, fork_id),
    ).fetchone())


def _author(db, row) -> str:
    """A batch's author by name: the reserved person principal reads as its owner label, an agent as its
    thread's title, "someone" otherwise."""
    from registry import shared_principals

    if row is None:
        return "someone"
    if row["author_kind"] == "agent":
        thread = db.execute("SELECT title FROM threads WHERE id=?", (row["author_id"],)).fetchone()
        return (thread["title"] if thread else None) or "someone"
    if str(row["author_id"]) == shared_principals.UI_PRINCIPAL:
        return shared_principals.owner_label(shared_principals.UI_PRINCIPAL, db=db)
    return "someone"
