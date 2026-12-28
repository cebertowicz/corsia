"""What a page task still owes its run: unanswered comment items and unchecked edits.

An item is answered when its recipient replies in its thread, resolves it, decides it or
acknowledges it; the hooks in those four writers call ``mark_thread``. An item whose thread is
resolved, or a suggestion that is decided, is not owed either, whoever did it (the person
included). An edit delivered before schema 223 had a check step is not owed one (``check_owed=0``)
and is read by nothing here. Any other edit is checked at the clean end of the run it was given to: ``give`` records that
run (or, for live delivery to the main run, the message that carries it) on every give path, and
the claim's release calls ``mark_edits_checked`` before its re-read, so an edit that landed during
the run and was never given to it stays open for the re-read. The agent's main run is one run for
edits (``MAIN``), whatever turn it is in: it was given a live-delivered edit only once one of
its turns took that message (``messages.active_turn_id``); a wake still queued is not a give. When
main lets go of the page for unrelated work, ``return_main_edits`` puts the edits it never checked
back to open, so no unrelated turn marks them. A delivered batch held an edit
when its count exceeds its comment rows, the rule ``plans.feedback_join`` reads; the edit's own row
is gone once it is delivered. Nothing here is shown to the person; the agent's break note ends with
``ALL_ANSWERED`` when the task owes nothing.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any

# A delivered batch on the page task that held an edit nobody has checked yet. An edit delivered
# before schema 223 is not owed a check (``check_owed=0``): never given, owed or counted.
_UNCHECKED_EDIT = """b.delivered_node_id=? AND b.state='delivered' AND b.check_owed=1 AND b.edit_checked_at IS NULL
    AND b.item_count > (SELECT COUNT(*) FROM doc_feedback_batch_items i WHERE i.batch_id=b.id)"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def mark_thread(db, comment_id: str, actor_id: str | None) -> int:
    """Mark answered every delivered item in the comment's thread that was given to ``actor_id``."""
    if not actor_id:
        return 0
    root = db.execute("SELECT COALESCE(parent_id,id) FROM doc_comments WHERE id=?", (comment_id,)).fetchone()
    if root is None:
        return 0
    from doceditor import health_records

    rows = db.execute(
        """SELECT i.comment_id,b.delivered_node_id,c.created_at,c.author_kind
           FROM doc_feedback_batch_items i JOIN doc_feedback_batches b ON b.id=i.batch_id
           JOIN doc_comments c ON c.id=i.comment_id
           WHERE i.answered_at IS NULL AND (c.id=? OR c.parent_id=?)
             AND b.state='delivered' AND b.recipient_id=? AND b.delivered_node_id IS NOT NULL""",
        (root[0], root[0], actor_id),
    ).fetchall()
    now = datetime.now(timezone.utc)
    changed = db.execute(
        """UPDATE doc_feedback_batch_items SET answered_at=?
           WHERE answered_at IS NULL
             AND comment_id IN (SELECT id FROM doc_comments WHERE id=? OR parent_id=?)
             AND batch_id IN (SELECT id FROM doc_feedback_batches WHERE state='delivered' AND recipient_id=?)""",
        (now.isoformat(), root[0], root[0], actor_id),
    ).rowcount
    health_records.answered(db, rows, actor_id, now)
    return changed


def begun(db, node_ids: list[str]) -> set[str]:
    """The page tasks among ``node_ids`` on which any run of the agent has answered a comment or checked an edit.

    One query for any number of tasks, none included, through the delivered-node index.
    """
    return {str(row[0]) for row in db.execute(
        """SELECT DISTINCT b.delivered_node_id FROM doc_feedback_batches b
           WHERE b.delivered_node_id IN (SELECT value FROM json_each(?)) AND (b.edit_checked_at IS NOT NULL
             OR EXISTS(SELECT 1 FROM doc_feedback_batch_items i WHERE i.batch_id=b.id AND i.answered_at IS NOT NULL))""",
        (json.dumps(node_ids),))}


# The agent's main run, whichever of its turns is running.
MAIN = "main"

# The batch was given to the main run: by name (taken at a break), or in a live message one of its
# turns took. A side run's batches carry its fork id.
_GIVEN_TO_MAIN = """(b.given_run IS 'main' OR EXISTS(SELECT 1 FROM messages m
    WHERE m.id=b.given_message_id AND m.active_turn_id IS NOT NULL))"""


def _given_to(run: str) -> tuple[str, tuple[str, ...]]:
    """SQL that is true when the batch was given to ``run``; ``IS`` keeps it true-or-false when
    ``given_run`` is NULL, so ``NOT`` of it still matches a batch never given."""
    return (_GIVEN_TO_MAIN, ()) if run == MAIN else ("(b.given_run IS ?)", (run,))


def give(db, batch_ids: list[str], *, run: str | None = None, message_id: str | None = None) -> None:
    """Record who was given these batches: ``run`` (a side run's fork id, or ``MAIN`` when the main
    run takes the page at a break), or ``message_id``, the message a live delivery to the main run
    wrote; exactly one of them."""
    if (run is None) == (message_id is None):
        raise ValueError("give takes exactly one of run or message_id")
    if not batch_ids:
        return
    marks = ",".join("?" for _ in batch_ids)
    db.execute(
        f"""UPDATE doc_feedback_batches SET given_run=?, given_message_id=?
            WHERE state='delivered' AND check_owed=1 AND id IN ({marks})""",
        (run, message_id, *batch_ids),
    )


def mark_edits_checked(db, node_id: str, run: str) -> int:
    """At a run's clean end: mark checked the page task's edits that were given to ``run``."""
    given, params = _given_to(run)
    return db.execute(
        f"""UPDATE doc_feedback_batches SET edit_checked_at=?
            WHERE id IN (SELECT b.id FROM doc_feedback_batches b WHERE {_UNCHECKED_EDIT} AND {given})""",
        (_now(), node_id, *params),
    ).rowcount


def return_main_edits(db, node_id: str) -> int:
    """When main lets go of the page for unrelated work: its edits not checked yet go back to
    open, given to no run, so they are routed like anything else still open."""
    return db.execute(
        f"""UPDATE doc_feedback_batches SET given_run=NULL, given_message_id=NULL
            WHERE id IN (SELECT b.id FROM doc_feedback_batches b WHERE {_UNCHECKED_EDIT}
                         AND (b.given_run IS 'main' OR b.given_message_id IS NOT NULL))""",
        (node_id,),
    ).rowcount


def return_edits(db, node_id: str, run: str) -> int:
    """A side run that failed checked nothing: the edits given to it go back to open, given to no run,
    so the run that next has the page is given them (a refusal is never permanent)."""
    return db.execute(
        f"""UPDATE doc_feedback_batches SET given_run=NULL
            WHERE id IN (SELECT b.id FROM doc_feedback_batches b WHERE {_UNCHECKED_EDIT} AND b.given_run IS ?)""",
        (node_id, run),
    ).rowcount


def unanswered(db, node_id: str) -> list[dict[str, Any]]:
    """The page task's comment items still owed, oldest first; ``suggestion`` marks a suggestion's root."""
    rows = db.execute(
        """SELECT i.batch_id, i.comment_id, c.body, b.artifact_id,
                  (c.id=r.id AND c.replacement IS NOT NULL) AS suggestion
           FROM doc_feedback_batch_items i
           JOIN doc_feedback_batches b ON b.id=i.batch_id
           JOIN doc_comments c ON c.id=i.comment_id
           JOIN doc_comments r ON r.id=COALESCE(c.parent_id,c.id)
           WHERE b.delivered_node_id=? AND b.state='delivered' AND i.answered_at IS NULL
             AND r.resolved=0 AND NOT (c.id=r.id AND r.decision IS NOT NULL)
           ORDER BY c.created_at, i.comment_id""",
        (node_id,),
    )
    return [dict(row) for row in rows]


def unchecked_edits(db, node_id: str, *, except_run: str | None = None) -> list[dict[str, Any]]:
    """The page task's edits not yet checked, oldest first; with ``except_run``, leaving out those
    given to that run."""
    where, params = _UNCHECKED_EDIT, [node_id]
    if except_run is not None:
        given, given_params = _given_to(except_run)
        where, params = f"{where} AND NOT {given}", [node_id, *given_params]
    rows = db.execute(
        f"""SELECT b.id AS batch_id, b.artifact_id, b.given_run, b.given_message_id FROM doc_feedback_batches b
            WHERE {where} ORDER BY b.created_at, b.id""",
        params,
    )
    return [dict(row) for row in rows]


def owed_batches(db, node_id: str) -> list[str]:
    """The page task's batches that still owe something: an unanswered item or an unchecked edit."""
    ids = [row["batch_id"] for row in unanswered(db, node_id)] + [row["batch_id"] for row in unchecked_edits(db, node_id)]
    return list(dict.fromkeys(str(batch_id) for batch_id in ids))


def main_on_page(db, thread_id: str, node_id: str) -> bool:
    """Whether the main run is on the page whatever its selection says. A page wake joins the task without
    selecting it, so a turn answering one reads as on unrelated work. Main is on the page when its running turn
    took a wake carrying the task's batches (``given_message_id`` -> ``messages.active_turn_id``) or a review it
    was given there (``page_reviews.main_wakes``), or when it holds still-owed batches given by name, which
    record no turn and stay its own until its next break."""
    from doceditor import page_reviews

    if any(row["running"] for row in page_reviews.main_wakes(db, thread_id, node_id)):
        return True
    if db.execute(
        """SELECT 1 FROM doc_feedback_batches b JOIN messages m ON m.id=b.given_message_id
           JOIN active_turns t ON t.id=m.active_turn_id
           WHERE b.delivered_node_id=? AND b.state='delivered' AND t.thread_id=? AND t.status='running' LIMIT 1""",
        (node_id, thread_id),
    ).fetchone():
        return True
    owed = owed_batches(db, node_id)
    marks = ",".join("?" for _ in owed)
    return bool(owed) and db.execute(
        f"SELECT 1 FROM doc_feedback_batches WHERE id IN ({marks}) AND given_run IS 'main' LIMIT 1", owed,
    ).fetchone() is not None


def cancel_untaken_wakes(db, thread_id: str, node_id: str) -> None:
    """Cancel, keeping each row, every wake to the main run that carries the page task's batches, or a review
    main was given there (``page_reviews.main_wakes``), and that no turn has claimed: the page is going to a side
    run, and the wake's text would show main the items, or ask it the review, that run answers. A page wake
    carries one task's batches only (its id names the task, ``plans.plan_wake.wake_id``).
    Runs in the caller's write, so no turn claims the wake between the read and the cancel."""
    from doceditor import page_reviews
    from infra.queued_input_settlement import cancel_queued

    rows = db.execute(
        """SELECT DISTINCT m.id, m.delivery_revision FROM doc_feedback_batches b JOIN messages m ON m.id=b.given_message_id
           WHERE b.delivered_node_id=? AND m.thread_id=? AND m.delivery_state='queued' AND m.active_turn_id IS NULL
             AND m.write_started_at IS NULL""",
        (node_id, thread_id),
    ).fetchall()
    untaken = {str(row["id"]): int(row["delivery_revision"]) for row in rows}
    for row in page_reviews.main_wakes(db, thread_id, node_id):
        if row["delivery_state"] == "queued" and row["active_turn_id"] is None and row["write_started_at"] is None:
            untaken[str(row["id"])] = int(row["delivery_revision"])
    for message_id, revision in untaken.items():
        cancel_queued(db, thread_id, message_id, revision, error="stale_plan_wake")


def owed_at_finish(db, node_id: str, run: str | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """What keeps the calling run (``MAIN``, or a side run's fork id) from finishing the page task
    (the finish check): unanswered comment items, and edits not given to that run. The caller's own clean end
    checks the edits it was given, so they do not count; the claim is never read here."""
    return unanswered(db, node_id), unchecked_edits(db, node_id, except_run=run)

# The break note's closing line, appended only when the task owes nothing at the moment the note is built.
ALL_ANSWERED = "Everything on {doc} is answered, so you can mark “{task}” done now."


def all_answered_line(db, node_id: str, *, doc: str, task: str) -> str | None:
    """The break note's last line: only when nothing on the page task is owed to the main
    run, by the same read as the finish check. Anything landing after the note is built gets the finish check's
    refusal; no line takes this back."""
    comments, edits = owed_at_finish(db, node_id, MAIN)
    if comments or edits:
        return None
    return ALL_ANSWERED.format(doc=doc, task=task)
