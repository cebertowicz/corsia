"""The agent's break, as its page tasks see it.

A break is a plans attempt transition for the agent's thread: a task selected (``START``) or let go
(``RELEASE``: settled, set aside or switched). Plans calls ``on_break`` once the transition has
committed (``plans.admission_attempts``), never inside its transaction. Here, in one write
transaction of its own:

- a page the main run holds while its new work is unrelated is let go: the edits it never
  checked go back to open, and what the task still owes is routed again, so a side run takes it;
  a settled page main holds stays until main's turn ends (``main_turn_end``);
- a page a side run left blocked (at an account usage limit, or because it couldn't start) is
  unblocked, and the main run takes it with whatever the task owes, whatever its new work: after
  either nothing on the page starts a run, and the agent takes it itself at its next break;
- main starting a page task is given what the task owes by name at the break: it takes a page no
  run holds, and keeps one it already holds (a delivery that selected the task for a free agent
  took the page without giving it anything), so a finish refused for an edit nobody was given is
  never refused for good; a batch a live wake carries is given when a turn takes that wake;
- everything the main run did not hear live (``doc_page_news``) goes into one note, grouped by
  page, oldest first, and the rows are deleted in the same transaction that queues it.

A thread with no claim, no news and no page task starting gets one read and no write. A failure is
logged and swallowed: the plan transition has already committed and must not be undone by it.
"""

from __future__ import annotations

import logging
import uuid

log = logging.getLogger(__name__)

START, RELEASE = "start", "release"

# One read decides whether a break has anything to do. The page-task test for a start reads the
# task's input link by its primary key; only then are its owed items read.
_ANYTHING = """SELECT EXISTS(SELECT 1 FROM doc_page_claims WHERE thread_id=?)
    OR EXISTS(SELECT 1 FROM doc_page_news WHERE thread_id=?)
    OR (? AND EXISTS(SELECT 1 FROM plan_node_artifact_links WHERE node_id=? AND role='input'))"""


def on_break(executor: str, node_id: str, kind: str) -> None:
    """Run the agent's break for its page tasks, after the plan transition committed."""
    from infra.database import get_db, write_transaction

    try:
        db = get_db()
        try:
            if not db.execute(_ANYTHING, (executor, executor, kind == START, node_id)).fetchone()[0]:
                return
            with write_transaction(db, scope="page_break") as connection:
                _break(connection, executor, node_id, kind)
        finally:
            db.close()
    except Exception:
        log.exception("page break failed thread=%s node=%s kind=%s", executor, node_id, kind)


def _break(db, thread_id: str, node_id: str, kind: str) -> None:
    from doceditor import page_claims

    limits: dict[str, str] = {}
    for claim in db.execute(
        "SELECT * FROM doc_page_claims WHERE thread_id=? ORDER BY claimed_at, node_id", (thread_id,),
    ).fetchall():
        page = str(claim["node_id"])
        if settled(db, page):
            # A side run keeps its row until it ends, and main until its turn ends: that end checks
            # the edits main was given, which let it finish.
            if claim["holder"] == page_claims.BLOCKED:
                db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
            continue
        if claim["holder"] == page_claims.MAIN:
            _main_lets_go(db, thread_id, page)
        elif claim["holder"] == page_claims.BLOCKED:
            limits[page] = _unblock(db, thread_id, page, str(claim["blocked_by"]))
    if kind == START and not settled(db, node_id):
        claim = page_claims.holder(db, node_id)
        if claim is None:
            main_takes(db, thread_id, node_id)
        elif claim["holder"] == page_claims.MAIN:
            _give_main(db, node_id, unwoken_only=True)
    _note(db, thread_id, limits)


def settled(db, node_id: str) -> bool:
    """Whether the page task is settled or gone: no run works it any more."""
    from plans import public

    row = db.execute("SELECT state, archived_at FROM plan_nodes WHERE id=?", (node_id,)).fetchone()
    return row is None or row["archived_at"] is not None or row["state"] in public.TERMINAL_STATES


def _main_lets_go(db, thread_id: str, page: str, *, landed: list[tuple] | None = None) -> None:
    """Main keeps the page on the page task, related work, or when free; on unrelated work it lets
    go, and its open items are routed again: what the task owes, and a review it has not submitted.
    ``landed`` is what is landing now (routing), which goes with them though not linked to the task yet."""
    from doceditor import feedback_answered, page_claims, page_reviews

    if page_claims.main_state(db, thread_id, page) != page_claims.UNRELATED:
        return
    feedback_answered.return_main_edits(db, page)
    db.execute("DELETE FROM doc_page_claims WHERE node_id=? AND holder='main'", (page,))
    if page_reviews.give_back(db, thread_id, page) or feedback_answered.owed_batches(db, page) or landed:
        page_claims.take_free(db, thread_id, page, landed or [], wake=False)


def _unblock(db, thread_id: str, page: str, blocked_by: str) -> str:
    """The blocked row goes and main takes the page if anything is owed, whatever its new work; no
    run is started. Returns the line for the note, for why the page was blocked (``blocked_by``: the side
    run stopped at a usage limit, or couldn't start), which says the page is main's only when it took it."""
    from doceditor import side_run_not_started, side_run_progress
    from prompts.comment_side_run import side_run_stopped

    db.execute("DELETE FROM doc_page_claims WHERE node_id=? AND holder='blocked'", (page,))
    taken = main_takes(db, thread_id, page)
    doc, task = _names(db, page)
    not_started = blocked_by == side_run_not_started.NO_COPY
    return side_run_stopped(doc=doc, task=task, at_limit=not not_started, not_started=not_started,
                            open_lines=side_run_progress.open_lines(db, page), taken=taken)


def main_takes(db, thread_id: str, page: str) -> bool:
    """Main takes a page no run holds with everything the task owes, a review waiting there
    included: when it starts the page task, at the break after a side run stopped at a limit or
    couldn't start, or when a side run failed short of a limit while main is free or on related work.
    A review fork already running on the page keeps it. True when main took the page."""
    from doceditor import feedback_answered, page_claims, page_reviews

    if page_reviews.claim_running(db, thread_id, page):
        return False
    if not feedback_answered.owed_batches(db, page) and page_reviews.waiting(db, thread_id, page) is None:
        return False
    if not page_claims.take(db, page, thread_id, page_claims.MAIN):
        return False
    _give_main(db, page)
    page_reviews.give_main(db, thread_id, page, wake=False)
    return True


def _give_main(db, page: str, *, unwoken_only: bool = False) -> None:
    """Take at the break: main is given every batch the task owes, by name. With ``unwoken_only``
    (main already held the page), a batch a live wake carries is left to be given when a turn takes it;
    a wake cancelled or failed before any turn took it (a paused plan's, say) carries nothing."""
    from doceditor import feedback_answered

    owed = feedback_answered.owed_batches(db, page)
    if unwoken_only and owed:
        marks = ",".join("?" for _ in owed)
        owed = [str(row[0]) for row in db.execute(
            f"""SELECT b.id FROM doc_feedback_batches b LEFT JOIN messages m ON m.id=b.given_message_id
                WHERE b.id IN ({marks}) AND (m.id IS NULL OR m.delivery_state IN ('cancelled','failed'))""", owed)]
    feedback_answered.give(db, owed, run=feedback_answered.MAIN)


def _names(db, page: str) -> tuple[str, str]:
    from doceditor import page_claims, side_run_progress
    from plans import public

    artifact_id = page_claims.page_artifact(db, page)
    doc = public.artifact_name(db, artifact_id) if artifact_id else "the page"
    return doc, side_run_progress.task_title(db, page)


def _note(db, thread_id: str, limits: dict[str, str]) -> None:
    """One note with everything main did not hear live, then the rows go, in this transaction."""
    from doceditor import feedback_answered
    from plans import public
    from prompts.comment_side_run import break_note

    rows = db.execute(
        "SELECT * FROM doc_page_news WHERE thread_id=? ORDER BY created_at, id", (thread_id,),
    ).fetchall()
    if not rows and not limits:
        return
    pages: dict[str, list[str]] = {}
    for row in rows:
        text = str(row["text"])
        pages.setdefault(str(row["node_id"]), []).append(
            f"New, waiting for you:\n{text}" if row["kind"] == "landed" else text)
    for page, line in limits.items():
        pages.setdefault(page, []).append(line)
    groups = []
    for page, lines in pages.items():
        doc, task = _names(db, page)
        answered = None if settled(db, page) else feedback_answered.all_answered_line(db, page, doc=doc, task=task)
        groups.append((doc, task, lines, answered))
    first = next(iter(pages))
    plan_id = str(db.execute("SELECT plan_id FROM plan_nodes WHERE id=?", (first,)).fetchone()[0])
    # The newest row names the note, so the same rows are never told twice; a note of limit lines
    # alone is new at every break.
    revision = str(rows[-1]["id"]) if rows else uuid.uuid4().hex
    message_id = public.append_page_news(db, recipient=thread_id, subject_id=first, revision=revision,
                                         plan_id=plan_id, content=break_note(groups))
    if message_id is None or not rows:
        # Nobody could be told: the rows wait for the thread's next break.
        return
    db.execute("DELETE FROM doc_page_news WHERE id IN ({})".format(",".join("?" for _ in rows)),
               [row["id"] for row in rows])


def main_turn_end(db, thread_id: str, *, clean: bool, drives: list[str] | None = None) -> int:
    """A main turn's clean end marks checked the edits given to main (by name, or in a
    message one of its turns took) on each page main holds while its selection is that page task or
    related work. A failed turn, or main with no selection or on unrelated work, marks nothing: an
    unrelated turn never checks an edit. A page task settled while main held it (the finish check let main
    finish because this end checks its edits) is marked on a clean end whatever the selection is now,
    and its row goes on any end. On a clean end, pages blocked because a side run had no copy pass to main;
    on a failed end they wait for a later break, avoiding repeated wakes on failure. Usage-limit blocks wait
    for the reset. Runs in the turn end's write; one indexed read when main holds or blocks no page.
    Returns the number of edits marked."""
    from doceditor import feedback_answered
    from plans import public

    claims = db.execute(
        "SELECT node_id, holder, blocked_by FROM doc_page_claims "
        "WHERE thread_id=? AND holder IN ('main','blocked')", (thread_id,)).fetchall()
    pages = [str(row[0]) for row in claims if row[1] == 'main']
    if clean:
        from doceditor import side_run_not_started

        for row in claims:
            if row[1] == 'blocked' and row[2] == side_run_not_started.NO_COPY:
                page = str(row[0])
                db.execute("DELETE FROM doc_page_claims WHERE node_id=? AND holder='blocked'", (page,))
                with public.collect_wake_recipients(db, drives):
                    side_run_not_started.main_takes(db, thread_id, page, [])
    done = [page for page in pages if settled(db, page)]
    selection = public.attributed_selection(db, thread_id) if clean and len(done) < len(pages) else None
    marked = 0
    for page in pages:
        if page in done:
            marked += feedback_answered.mark_edits_checked(db, page, feedback_answered.MAIN) if clean else 0
            db.execute("DELETE FROM doc_page_claims WHERE node_id=? AND holder='main'", (page,))
        elif selection is not None and public.related_to_page_task(db, str(selection["node_id"]), page):
            marked += feedback_answered.mark_edits_checked(db, page, feedback_answered.MAIN)
    return marked
