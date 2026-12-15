"""The one claim on a page task: which run of its agent has the page.

A row in ``doc_page_claims`` is keyed by the page task's node id. ``holder`` is ``main`` (the
agent's main run, one run whatever turn it is in), ``fork`` (a side run, ``fork_id``)
or ``blocked`` (a side run failed at a limit: no run holds and none may start until the thread's
next break).
"""

from __future__ import annotations

import uuid

# Only a side run moves the task while holding its page. Main's claim lasts between its turns, so the
# task's own condition says whether main is moving it; a blocked row is a wait, not a run.
_HELD = "SELECT node_id FROM doc_page_claims WHERE holder='fork'"


def held(db, node_ids) -> set[str]:
    """The page tasks among ``node_ids`` whose page a side run holds now (the row reads as working).

    One query whatever the number of nodes: the table holds one row per page being worked, so it is
    read whole and matched here, never one query per node or an id list past SQLite's variable limit.
    """
    wanted = {str(node_id) for node_id in node_ids}
    if not wanted:
        return set()
    return {str(row[0]) for row in db.execute(_HELD)} & wanted

MAIN, FORK, BLOCKED = "main", "fork", "blocked"
# Where the agent's main run is when something lands on a page no run holds.
FREE, RELATED, UNRELATED = "free", "related", "unrelated"


def holder(db, node_id: str):
    """The page task's claim row, or None when no run has the page."""
    return db.execute("SELECT * FROM doc_page_claims WHERE node_id=?", (node_id,)).fetchone()


def take(db, node_id: str, thread_id: str, who: str, fork_id: str | None = None) -> bool:
    """Take the page task's one claim in a single step; True only for the run that won it.

    Runs inside the caller's write transaction. Two deliveries in the same second serialize on the
    write lock, so the second finds the row and goes to its holder instead.
    """
    from datetime import datetime, timezone

    return db.execute(
        "INSERT INTO doc_page_claims(node_id,thread_id,holder,fork_id,claimed_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(node_id) DO NOTHING",
        (node_id, thread_id, who, fork_id, datetime.now(timezone.utc).isoformat()),
    ).rowcount == 1


def main_state(db, thread_id: str, node_id: str) -> str:
    """Free (no running turn), related (its selection is the page task or related to it) or unrelated."""
    from core.artifact_review_runtime import has_running_turn
    from plans import public

    if not has_running_turn(db, thread_id):
        return FREE
    selection = public.attributed_selection(db, thread_id)
    if selection is not None and public.related_to_page_task(db, str(selection["node_id"]), node_id):
        return RELATED
    return UNRELATED


def route(db, recipient: str, node_id: str, batch, items: list[dict], *, selected: bool = False) -> str:
    """Hand what just landed on the page task to the run that takes it, in routing order; return the holder.

    Runs in the delivery's write transaction, after the batch joined or opened the task:
    - a run has the page: main hears it now; a side run's item waits on the task until that run
      lets go (before side runs take input mid-run), and the main run is told at its next break
      unless it is on related work;
    - no run has it and the agent is free or on related work: main takes the page and hears it now,
      unless this delivery just selected the task for it, whose selection already carries the items
      (main is given them when it starts the task, at that break);
    - no run has it and the agent is on unrelated work: a side run takes the page with every item the
      task still owes, and starts once this transaction commits.
    A blocked page (a side run failed at a limit) keeps the item on the task for the agent's next break.
    A review fork that started before the task existed has the page: the item waits for it.
    """
    from doceditor import page_news, page_reviews

    batch_id, artifact_id = _value(batch, "id"), _value(batch, "artifact_id")
    for _attempt in range(2):
        claim = holder(db, node_id)
        if claim is None:
            if page_reviews.claim_running(db, recipient, node_id, artifact_id):
                continue
            taken = take_free(db, recipient, node_id, [(batch, items)], wake=not selected)
            if taken is not None:
                return taken
            continue
        if claim["holder"] == MAIN:
            _wake_main(db, node_id, [(batch, items)])
            return MAIN
        if claim["holder"] == BLOCKED or main_state(db, recipient, node_id) != RELATED:
            page_news.add(db, thread_id=recipient, node_id=node_id, kind="landed", batch_id=batch_id,
                          text=page_news.item_lines(db, items, artifact_id))
        return str(claim["holder"])
    # A take is lost only to a row another writer committed first, which the re-read finds.
    raise RuntimeError(f"page claim on {node_id} was neither taken nor found")


def take_free(db, thread_id: str, node_id: str, landed: list[tuple], *, wake: bool) -> str | None:
    """Take a page no run has (main if related or free, else a side run); None when another writer took it first.

    ``landed`` is what the main run hears now if it takes the page: (batch, items) pairs, all in one
    wake. A side run is given every batch the task owes, ``landed`` included (a batch landing
    now is not linked to the task until its delivery commits), and starts after commit.
    A review waiting on the task goes with the page: main is given it, and a side run is that
    review's own fork, which is given no batch (they wait for its release). A review fork already
    running on the page has it.
    """
    from doceditor import feedback_answered, page_reviews
    from infra.write_effects import after_commit

    if page_reviews.claim_running(db, thread_id, node_id):
        return FORK
    if main_state(db, thread_id, node_id) == UNRELATED:
        if page_reviews.waiting(db, thread_id, node_id) is not None:
            return FORK if page_reviews.start_waiting(db, thread_id, node_id) else None
        fork_id = str(uuid.uuid4())
        if not take(db, node_id, thread_id, FORK, fork_id):
            return None
        landing = [_value(batch, "id") for batch, _items in landed]
        owed = list(dict.fromkeys([*landing, *feedback_answered.owed_batches(db, node_id)]))
        feedback_answered.give(db, owed, run=fork_id)
        after_commit(db, lambda: start_side_run(fork_id))
        return FORK
    if not take(db, node_id, thread_id, MAIN):
        return None
    page_reviews.give_main(db, thread_id, node_id, wake=wake)
    if wake and landed:
        _wake_main(db, node_id, landed)
    return MAIN


def drop_for_thread(db, thread_id: str) -> None:
    """Drop an archived thread's main and blocked claims: no turn end or break of that thread will let go
    of them (the thread's lifecycle cleanup calls this). A side run's row is left to its own release or
    failure."""
    db.execute("DELETE FROM doc_page_claims WHERE thread_id=? AND holder IN ('main','blocked')", (thread_id,))


def page_artifact(db, node_id: str) -> str | None:
    """The page a page task is for: the document its latest delivered batch is on.

    The claim row keeps no artifact (flag 8); a batch re-keyed to its document's live identity
    carries that identity, so the latest one names the page as it is now. A task opened for a review
    alone holds no batch; its input link names the page.
    """
    row = db.execute(
        "SELECT artifact_id FROM doc_feedback_batches WHERE delivered_node_id=? ORDER BY created_at DESC, id DESC LIMIT 1",
        (node_id,),
    ).fetchone() or db.execute(
        "SELECT artifact_id FROM plan_node_artifact_links WHERE node_id=? AND role='input' LIMIT 1", (node_id,),
    ).fetchone()
    return None if row is None else str(row[0])


def release_side_run(db, fork_id: str, *, note: str | None, writes: int,
                     follow_ups: list[tuple[str, str]] | tuple = (), settle: bool = False) -> str | None:
    """A side run's clean end, in one write transaction.

    Marks checked the edits it was given, appends its note for the agent to the page task, leaves a
    news row for the main run's next break unless main is on related work, and lets go of the page.
    The follow-ups it added to the task (``follow_ups``, each id and title) are listed in that row,
    or in a row of their own when main heard the end live (``_news``).
    Then the re-read: a batch the task owes that was never given to this run (it landed while the
    run held the page), and a review that waited on the task, are routed again; what
    this run was given and left open waits for the main run, as the run was told. With ``settle`` (a
    comment side run's clean end) a task left owing nothing is marked done first,
    and its row or progress note says so. A review fork lets go here too, with no note, no writes
    counted and no settling: its submit settles the task. A run whose thread is archived only lets go
    (``_thread_gone``). Returns the new holder, or None when the page is free.
    """
    from doceditor import feedback_answered, side_run_progress
    from plans import public
    from doceditor.feedback_settlement import open_review
    from prompts.comment_side_run import SIDE_RUN_SETTLED, progress_end

    claim = db.execute("SELECT * FROM doc_page_claims WHERE fork_id=? AND holder='fork'", (fork_id,)).fetchone()
    if claim is None:
        return None
    node_id, thread_id = str(claim["node_id"]), str(claim["thread_id"])
    doc = _doc(db, node_id)
    feedback_answered.mark_edits_checked(db, node_id, fork_id)
    if note:
        from prompts.comment_side_run import note_block

        # Once per run, through the notes' one path: it advances the task's revision.
        public.append_task_note(db, node_id, note_block(doc, note), event="side_run_note_appended", key="fork_id",
                                value=fork_id, provenance="document.side_run")
    if _thread_gone(db, thread_id):
        db.execute("DELETE FROM doc_page_claims WHERE node_id=? AND fork_id=?", (node_id, fork_id))
        return None
    # Owing nothing: no unanswered comment, edit main hasn't checked, batch never given or open review.
    owed = feedback_answered.owed_at_finish(db, node_id, feedback_answered.MAIN)
    related = main_state(db, thread_id, node_id) == RELATED  # before settling: a done task relates to nothing
    settled = settle and not (any(owed) or _never_given(db, node_id, fork_id) or open_review(db, node_id)) and (
        public.settle_side_run_node(db, node_id, page=doc))
    # Main on related work hears the end in its progress note; otherwise, or if it can't be told, a row waits.
    told = side_run_progress.tell(db, node_id, thread_id, fork_id, progress_end(
        finished=True, open_lines="", settled_page=doc if settled else None), related=related)
    news = None if told is not None else _side_run_news(db, node_id, fork_id, doc=doc, note=note, writes=writes)
    _news(db, thread_id, node_id, f"{news}\n{SIDE_RUN_SETTLED.format(page=doc)}" if news and settled else news,
          doc, follow_ups)
    db.execute("DELETE FROM doc_page_claims WHERE node_id=? AND fork_id=?", (node_id, fork_id))
    return reroute(db, thread_id, node_id, fork_id)


def reroute(db, thread_id: str, node_id: str, fork_id: str) -> str | None:
    """The re-read once ``fork_id`` has let go: a batch the task owes that was never given to that run
    (it landed while the run held the page), and a review that waited on the task, are routed
    again. Returns the new holder, or None when the page stays free."""
    from doceditor import page_reviews

    landed = _never_given(db, node_id, fork_id)
    if not landed and page_reviews.waiting(db, thread_id, node_id) is None:
        return None
    return take_free(db, thread_id, node_id, landed, wake=True)


def fail_side_run(db, fork_id: str, *, at_limit: bool, withdrawn: bool = False,
                  follow_ups: list[tuple[str, str]] | tuple = ()) -> bool:
    """A side run that failed: no re-read. At an account usage limit the page is blocked
    until the thread's next break. Otherwise main free or on related work takes the page with what
    the task owes, by name, so the progress line's "the page is yours now" holds and main can finish
    the task; with main on unrelated work the page is let go, and a failure never starts a run.
    A withdrawn run (a cancelled review fork) did not fail: what is open on the task is routed as at
    a clean release, so main free or on related work takes the page and is woken with what landed;
    its progress line, or a free main's news row, lists nothing open, since that wake carries it.
    Either way the edits it never checked go back to open, so the run that next has the page is given
    them and no finish stays refused for good. Main on related work gets no news row; it hears the
    end through its progress note.
    A blocked page's line is written by the break that unblocks it, where the main run takes the
    page, so a stop at a limit leaves no row and no progress line here. The follow-ups the run added
    before it stopped are still listed for main's next break, at a limit too (``_news``). A run whose
    thread is archived only lets go, at a limit too (``_thread_gone``)."""
    from doceditor import feedback_answered, side_run_progress
    from prompts.comment_side_run import progress_end

    claim = db.execute("SELECT * FROM doc_page_claims WHERE fork_id=? AND holder='fork'", (fork_id,)).fetchone()
    if claim is None:
        return False
    node_id, thread_id = str(claim["node_id"]), str(claim["thread_id"])
    feedback_answered.return_edits(db, node_id, fork_id)
    if _thread_gone(db, thread_id):
        db.execute("DELETE FROM doc_page_claims WHERE node_id=? AND fork_id=?", (node_id, fork_id))
        return True
    from prompts.comment_side_run import side_run_stopped

    still_open = "" if withdrawn or at_limit else open_lines(db, node_id)
    told = at_limit or side_run_progress.tell(db, node_id, thread_id, fork_id, progress_end(
        finished=False, open_lines=still_open)) is not None
    if not told or follow_ups:
        doc = _doc(db, node_id)
        _news(db, thread_id, node_id, None if told else side_run_stopped(
            doc=doc, task=task_title(db, node_id), at_limit=at_limit, open_lines=still_open), doc, follow_ups)
    if at_limit:
        db.execute("UPDATE doc_page_claims SET holder='blocked', fork_id=NULL WHERE node_id=? AND fork_id=?",
                   (node_id, fork_id))
    else:
        db.execute("DELETE FROM doc_page_claims WHERE node_id=? AND fork_id=?", (node_id, fork_id))
        if withdrawn:
            reroute(db, thread_id, node_id, fork_id)
        elif main_state(db, thread_id, node_id) != UNRELATED:
            from doceditor.page_breaks import main_takes

            main_takes(db, thread_id, node_id)
    return True


def main_turn_end(db, thread_id: str, *, clean: bool) -> int:
    """A main turn's clean end marks checked the edits given to main (by name, or in a
    message one of its turns took) on each page main holds while its selection is that page task or
    related work. A failed turn, or main with no selection or on unrelated work, marks nothing: an
    unrelated turn never checks an edit. A page task settled while main held it (the finish check let main
    finish because this end checks its edits) is marked on a clean end whatever the selection is now,
    and its row goes on any end. Runs in the turn end's write; one indexed read when main holds no
    page. Returns the number of edits marked."""
    from doceditor import feedback_answered, page_breaks
    from plans import public

    pages = [str(row[0]) for row in db.execute(
        "SELECT node_id FROM doc_page_claims WHERE thread_id=? AND holder='main'", (thread_id,))]
    settled = [page for page in pages if page_breaks.settled(db, page)]
    selection = public.attributed_selection(db, thread_id) if clean and len(settled) < len(pages) else None
    marked = 0
    for page in pages:
        if page in settled:
            marked += feedback_answered.mark_edits_checked(db, page, feedback_answered.MAIN) if clean else 0
            db.execute("DELETE FROM doc_page_claims WHERE node_id=? AND holder='main'", (page,))
        elif selection is not None and public.related_to_page_task(db, str(selection["node_id"]), page):
            marked += feedback_answered.mark_edits_checked(db, page, feedback_answered.MAIN)
    return marked


def _side_run_news(db, node_id: str, fork_id: str, *, doc: str, note: str | None, writes: int) -> str:
    from prompts.comment_side_run import side_run_news

    comments, answered = db.execute(
        """SELECT COUNT(*), COUNT(i.answered_at) FROM doc_feedback_batch_items i
           JOIN doc_feedback_batches b ON b.id=i.batch_id WHERE b.delivered_node_id=? AND b.given_run IS ?""",
        (node_id, fork_id),
    ).fetchone()
    # An edit is checked, not answered: the run's clean end has just marked the ones it was given.
    checked = db.execute(
        """SELECT COUNT(*) FROM doc_feedback_batches b WHERE b.delivered_node_id=? AND b.given_run IS ?
           AND b.edit_checked_at IS NOT NULL
           AND b.item_count > (SELECT COUNT(*) FROM doc_feedback_batch_items i WHERE i.batch_id=b.id)""",
        (node_id, fork_id),
    ).fetchone()[0]
    return side_run_news(doc=doc, task=task_title(db, node_id), answered=answered, comments=comments,
                         checked=checked, writes=writes, open_lines=open_lines(db, node_id), note=note)


def open_lines(db, node_id: str) -> str:
    """What the page task still owes the main run, one line per item; empty when nothing is owed."""
    from doceditor import feedback_answered
    from plans import public

    comments, edits = feedback_answered.owed_at_finish(db, node_id, feedback_answered.MAIN)
    return public.owed_lines(db, comments, edits) if comments or edits else ""


def task_title(db, node_id: str) -> str:
    from plans import public

    return str(public.get_node(node_id, db=db).title)


def _doc(db, node_id: str) -> str:
    from plans import public

    artifact_id = page_artifact(db, node_id)
    return public.artifact_name(db, artifact_id) if artifact_id else "the page"


def _news(db, thread_id: str, node_id: str, end: str | None, doc: str, follow_ups) -> None:
    """A side run's one row for main's next break: its end unless main heard that live (``end`` None),
    then the follow-ups it added, which main never hears live; no row when there is neither."""
    from doceditor import page_news
    from prompts.comment_side_run import follow_ups_added

    text = "\n\n".join(([end] if end else []) + ([follow_ups_added(doc, list(follow_ups))] if follow_ups else []))
    if text:
        page_news.add(db, thread_id=thread_id, node_id=node_id, kind="side_run", text=text)


def _thread_gone(db, thread_id: str) -> bool:
    """Whether the side run's thread can take no input (archived, purged or being deleted), read as a
    plan wake reads it. Its run's end then leaves no claim, news or wake: no break of that thread would
    read or let go of them, and what the task owes waits for the break that starts it once the thread is
    back."""
    from infra.thread_inputs import thread_admission_state

    return thread_admission_state(db, thread_id, allow_unavailable=True) is None


def _never_given(db, node_id: str, fork_id: str) -> list[tuple]:
    """The owed batches that landed while ``fork_id`` held the page, each with its items, oldest first.

    Delivery has already moved an edit into the task's description, so its item is one line pointing there.
    """
    from doceditor import feedback_answered
    from plans import public

    owed = feedback_answered.owed_batches(db, node_id)
    if not owed:
        return []
    marks = ",".join("?" for _ in owed)
    rows = db.execute(
        f"SELECT * FROM doc_feedback_batches WHERE id IN ({marks}) AND given_run IS NOT ? ORDER BY created_at, id",
        (*owed, fork_id),
    ).fetchall()
    return [(row, public.with_delivered_edit(db, row, public.load_feedback_items(db, row))) for row in rows]


def _value(batch, key: str) -> str:
    return str(batch[key] if hasattr(batch, "keys") else getattr(batch, key))


def _wake_main(db, node_id: str, landed: list[tuple]) -> None:
    """Wake the main run once with every landed batch; it is given them once one of its turns takes the
    wake."""
    from doceditor import feedback_answered
    from plans import public

    message_id = public.wake_page_holder(db, node_id, landed)
    if message_id is not None:
        feedback_answered.give(db, [_value(batch, "id") for batch, _items in landed], message_id=message_id)


def start_side_run(fork_id: str) -> None:
    """Submit the side run to the app loop once the claim that names it has committed."""
    import infra.app_loop as app_loop
    from core.comment_side_run_runtime import start

    app_loop.submit(start(fork_id))
