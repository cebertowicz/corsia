"""Waking the agent's main run with what a page task owes, once main has the page (``doceditor.page_claims``)."""

from __future__ import annotations


def owed(db, node_id: str, never_given_to: str | None = None) -> list[tuple]:
    """The batches the task owes, each with its items, oldest first; with ``never_given_to``, only those
    that landed while that run held the page.

    Delivery has already moved an edit into the task's description, so its item is one line pointing there.
    """
    from doceditor import feedback_answered
    from plans import public

    owed_ids = feedback_answered.owed_batches(db, node_id)
    if not owed_ids:
        return []
    marks = ",".join("?" for _ in owed_ids)
    rows = db.execute(
        f"SELECT * FROM doc_feedback_batches WHERE id IN ({marks}) AND (? IS NULL OR given_run IS NOT ?) "
        "ORDER BY created_at, id", (*owed_ids, never_given_to, never_given_to),
    ).fetchall()
    return [(row, public.with_delivered_edit(db, row, public.load_feedback_items(db, row))) for row in rows]


def wake_main(db, node_id: str, landed: list[tuple], *, lead: str = "") -> str | None:
    """Wake the main run once with every landed batch, ``lead`` first; it is given them once one of its turns
    takes the wake. Returns the wake's id, or None when none was written (the caller then gives them by
    name). A wake's id is its batches, so the same batches again return their earlier wake, or, when that
    one was cancelled or failed, a re-wake named by it (``wake_page_holder``)."""
    from doceditor import feedback_answered
    from doceditor.page_claims import batch_field
    from plans import public

    message_id = public.wake_page_holder(db, node_id, landed, lead=lead)
    if message_id is not None:
        feedback_answered.give(db, [batch_field(batch, "id") for batch, _items in landed], message_id=message_id)
    return message_id


def wake_or_give(db, node_id: str, landed: list[tuple], *, lead: str = "") -> bool:
    """Main took the page: wake it once with ``landed`` (``wake_main``), or, when no live wake carries them,
    give them to it by name, so its finish is never refused for batches no turn will take. True when they
    went out in a wake."""
    from doceditor import feedback_answered
    from doceditor.page_claims import batch_field

    if wake_main(db, node_id, landed, lead=lead) is not None:
        return True
    feedback_answered.give(db, [batch_field(batch, "id") for batch, _items in landed], run=feedback_answered.MAIN)
    return False


def free_main_wakes(db, thread_id: str, node_id: str, *, lead: str, review=None,
                    landed: list[tuple] | tuple = ()) -> bool | None:
    """A run let go of the page while main is free: main takes it and is woken once with every batch the
    task owes and ``landed`` (a delivery's batch, not linked to the task until it commits), the run's end
    (``lead``, which lists nothing the wake carries) first; a review waiting there, or ``review`` (one just
    placed on the task), is given to it in a wake of its own, which opens with the end when no batch is
    owed. True when the end went out in a wake; None when nothing is open or main could not take the page;
    False when main took it but no wake was written: main is then given the batches by name, and the end
    waits in a row."""
    from doceditor import page_reviews
    from doceditor.page_claims import MAIN, batch_field, take

    owed_now = owed(db, node_id)
    known = {batch_field(batch, "id") for batch, _items in owed_now}
    landed = [*owed_now, *(pair for pair in landed if batch_field(pair[0], "id") not in known)]
    if not (landed or review is not None or page_reviews.waiting(db, thread_id, node_id) is not None) or not take(
            db, node_id, thread_id, MAIN):
        return None
    page_reviews.give_main(db, thread_id, node_id, wake=True)
    woke = bool(landed) and wake_or_give(db, node_id, landed, lead=lead)
    if review is not None:
        woke = page_reviews.wake_main(db, node_id, review, lead="" if woke else lead) is not None or woke
    return woke
