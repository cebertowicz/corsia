"""The agent's break, as its page tasks see it (O11, O12, O16, O28, O31, O34, O39 (4), O41).

A break is a plans attempt transition for the agent's thread: a task selected (``START``) or let go
(``RELEASE``: settled, set aside or switched). Plans calls ``on_break`` once the transition has
committed (``plans.admission_attempts``), never inside its transaction. Here, in one write
transaction of its own:

- a page the main run holds while its new work is unrelated is let go (O11): the edits it never
  checked go back to open, and what the task still owes follows rule 3, so a side run takes it;
  a settled page main holds stays until main's turn ends (``page_claims.main_turn_end``);
- a page a side run left blocked at an account usage limit (O16) is unblocked and follows rule 3
  from the main run's new state: main takes it on related work or when free, a new side run on
  unrelated work (O41), at most one per page per break;
- main starting a page task no run holds takes the page and is given what the task owes (O31:
  'take at the break'), so a finish refused for an edit nobody was given is never refused for good;
- everything the main run did not hear live (``doc_page_news``) goes into one note, grouped by
  page, oldest first, and the rows are deleted in the same transaction that queues it (O34 (3)).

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
    """Run the agent's break for its page tasks, after the plan transition committed (O12)."""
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
            # the edits main was given, which let it finish (O7, O35 (3)).
            if claim["holder"] == page_claims.BLOCKED:
                db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (page,))
            continue
        if claim["holder"] == page_claims.MAIN:
            _main_lets_go(db, thread_id, page)
        elif claim["holder"] == page_claims.BLOCKED:
            limits[page] = _unblock(db, thread_id, page)
    if kind == START and page_claims.holder(db, node_id) is None and not settled(db, node_id):
        _take_at_start(db, thread_id, node_id)
    _note(db, thread_id, limits)


def settled(db, node_id: str) -> bool:
    """Whether the page task is settled or gone: no run works it any more."""
    from plans import public

    row = db.execute("SELECT state, archived_at FROM plan_nodes WHERE id=?", (node_id,)).fetchone()
    return row is None or row["archived_at"] is not None or row["state"] in public.TERMINAL_STATES


def _main_lets_go(db, thread_id: str, page: str) -> None:
    """O11: main keeps the page on the page task, related work, or when free; on unrelated work it lets
    go, and its open items follow rule 3: what the task owes, and a review it has not submitted (O44)."""
    from doceditor import feedback_answered, page_claims, page_reviews

    if page_claims.main_state(db, thread_id, page) != page_claims.UNRELATED:
        return
    feedback_answered.return_main_edits(db, page)
    db.execute("DELETE FROM doc_page_claims WHERE node_id=? AND holder='main'", (page,))
    if page_reviews.give_back(db, thread_id, page) or feedback_answered.owed_batches(db, page):
        page_claims.take_free(db, thread_id, page, [], wake=False)


def _unblock(db, thread_id: str, page: str) -> str:
    """O16, O41: the blocked row goes and the page follows rule 3 from main's new state; returns the
    limit line for the note, which says what happened at this break."""
    from doceditor import feedback_answered, page_claims, page_reviews
    from prompts.comment_side_run import side_run_stopped

    db.execute("DELETE FROM doc_page_claims WHERE node_id=? AND holder='blocked'", (page,))
    holder = None
    if feedback_answered.owed_batches(db, page) or page_reviews.waiting(db, thread_id, page) is not None:
        holder = page_claims.take_free(db, thread_id, page, [], wake=False)
        if holder == page_claims.MAIN:
            _give_main(db, page)
    doc, task = _names(db, page)
    return side_run_stopped(doc=doc, task=task, at_limit=True, open_lines=page_claims.open_lines(db, page),
                            new_run=holder == page_claims.FORK)


def _take_at_start(db, thread_id: str, page: str) -> None:
    """O31: main starting a page task no run holds takes the page with everything the task owes,
    a review waiting there included (O44); a review fork already running on the page keeps it."""
    from doceditor import feedback_answered, page_claims, page_reviews

    if page_reviews.claim_running(db, thread_id, page):
        return
    if not feedback_answered.owed_batches(db, page) and page_reviews.waiting(db, thread_id, page) is None:
        return
    if page_claims.take(db, page, thread_id, page_claims.MAIN):
        _give_main(db, page)
        page_reviews.give_main(db, thread_id, page, wake=False)


def _give_main(db, page: str) -> None:
    """Take at the break: main is given every batch the task owes, by name (O35)."""
    from doceditor import feedback_answered

    feedback_answered.give(db, feedback_answered.owed_batches(db, page), run=feedback_answered.MAIN)


def _names(db, page: str) -> tuple[str, str]:
    from doceditor import page_claims
    from plans import public

    artifact_id = page_claims.page_artifact(db, page)
    doc = public.artifact_name(db, artifact_id) if artifact_id else "the page"
    return doc, page_claims.task_title(db, page)


def _note(db, thread_id: str, limits: dict[str, str]) -> None:
    """One note with everything main did not hear live, then the rows go, in this transaction (O34 (3))."""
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
