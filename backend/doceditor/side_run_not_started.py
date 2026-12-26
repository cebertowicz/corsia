"""A comment side run that couldn't start: no exact copy of the agent's last send could be made, and a side
run never starts cold (``core.fork_last_send``).

Nothing ran, so nothing was written and there is nothing to tell live. Main on unrelated work: the page is
held blocked (``blocked_by='no_copy'``), so later comments don't each try another start, and the agent
takes the page at its next break or clean turn end with everything still open (``page_breaks``). Main free or on
related work: main takes the page and is woken once with everything the task owes. A comment that lands on
a page blocked this way while main is free or on related work does the same (``page_claims.route``). A
page blocked at an account usage limit is different: the agent's own task comes first after the reset, so
nothing there wakes it.

One case gets another start before that break: the chat was too full for a copy, and has been summarized since
(``start_again``, asked by ``core.side_run_after_summary``).
"""

from __future__ import annotations

NO_COPY, USAGE_LIMIT = "no_copy", "usage_limit"


def fail(db, thread_id: str, node_id: str, fork_id: str) -> None:
    """The run's end, in its failure's write transaction: block the page, or hand it to main."""
    from doceditor import page_claims

    if page_claims.main_state(db, thread_id, node_id) == page_claims.UNRELATED:
        db.execute("UPDATE doc_page_claims SET holder='blocked', fork_id=NULL, blocked_by=? "
                   "WHERE node_id=? AND fork_id=?", (NO_COPY, node_id, fork_id))
        return
    db.execute("DELETE FROM doc_page_claims WHERE node_id=? AND fork_id=?", (node_id, fork_id))
    main_takes(db, thread_id, node_id, [])


def start_again(db, thread_id: str, node_id: str, turn_id: str, fork_id: str) -> bool:
    """The side run ``fork_id`` takes a page still blocked for no copy, with everything the task owes by now, and
    starts after commit. Runs in the caller's write transaction, so nothing here can change under it.

    False, with nothing written, when today's path has the page or will answer it: the block is gone, the turn it was
    refused in has ended, the agent is free or on related work, the task is settled or owes nothing, or a review
    of the page is running or waiting there (the break gives main both)."""
    from doceditor import feedback_answered, page_breaks, page_claims, page_reviews

    claim = page_claims.holder(db, node_id)
    if claim is None or claim["blocked_by"] != NO_COPY or claim["thread_id"] != thread_id:
        return False
    same_turn = db.execute("SELECT 1 FROM active_turns WHERE id=? AND thread_id=? AND status='running'",
                           (turn_id, thread_id)).fetchone()
    if same_turn is None or page_claims.main_state(db, thread_id, node_id) != page_claims.UNRELATED:
        return False
    if page_breaks.settled(db, node_id) or not feedback_answered.owed_batches(db, node_id):
        return False
    if page_reviews.waiting(db, thread_id, node_id) or page_reviews.running(db, thread_id, node_id):
        return False
    db.execute("DELETE FROM doc_page_claims WHERE node_id=? AND holder='blocked'", (node_id,))
    return page_claims.take_for_side_run(db, thread_id, node_id, [], fork_id)


def main_takes(db, thread_id: str, node_id: str, landed: list[tuple]) -> bool:
    """Main, free or on related work, takes a page no run holds and is woken once with everything the task
    owes and ``landed`` (what is landing now), the couldn't-start line first. When no wake can be written it
    is given them by name and the line waits in a news row. True when main took the page; with nothing open
    it isn't, and the row says the page isn't its."""
    from doceditor import page_wakes, side_run_progress

    def line(taken: bool, listed: str = "") -> str:
        return side_run_stopped(db, node_id, taken=taken, open_lines=listed)

    woke = page_wakes.free_main_wakes(db, thread_id, node_id, lead=line(True), landed=landed)
    if not woke:
        side_run_progress.add_news(db, thread_id, node_id, line(
            woke is not None, side_run_progress.open_lines(db, node_id) if woke is not None else ""))
    return woke is not None


def side_run_stopped(db, node_id: str, *, taken: bool, open_lines: str) -> str:
    from doceditor import side_run_progress
    from prompts.comment_side_run import side_run_stopped as text

    return text(doc=side_run_progress.page_name(db, node_id), task=side_run_progress.task_title(db, node_id),
                at_limit=False, not_started=True, open_lines=open_lines, taken=taken)
