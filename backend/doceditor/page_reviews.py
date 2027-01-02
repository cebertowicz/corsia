"""Reviews on a page task, as the page's one claim sees them.

A review asked of an agent that already has a task for the page is routed like anything
else landing there: the run that has the page hears it, the main run takes it when free or on
related work, and only on unrelated work does a review side run (the review fork) take the page.
A review fork holds the page's claim as its fork for as long as it runs, so no second run of the
agent works the page beside it, and it lets go through the side runs' one release step.

A review that lands while a side run has the page, or while the page is blocked, waits on the
task: its request is handed back with reason ``page_task`` and keeps the fork id it would run as,
until the page's next holder is chosen at a release or a break. A side run chosen then is that
review's fork; main is given it by clearing the fork id. A request handed back this way reads as
requested, not unfinished.
"""

from __future__ import annotations

import uuid

PAGE_TASK = "page_task"
# A review fork that stopped at an account usage limit (core.fork_failures.ForkUsageLimit): its page
# is blocked until the agent's next break.
USAGE_LIMIT = "usage_limit"


def waiting(db, thread_id: str, node_id: str):
    """The review waiting on this page task for a run, or None (at most one: a reviewer has one open
    request per document)."""
    return db.execute(
        "SELECT * FROM doc_review_requests WHERE reviewer_thread_id=? AND node_id=? AND state='handed_back' "
        "AND reason=? AND fork_id IS NOT NULL ORDER BY created_at, id LIMIT 1",
        (thread_id, node_id, PAGE_TASK),
    ).fetchone()


def running(db, thread_id: str, node_id: str, artifact_id: str | None = None) -> str | None:
    """The fork id of a review fork of the thread already running on this page, or None."""
    from doceditor import page_claims

    artifact_id = artifact_id or page_claims.page_artifact(db, node_id)
    if artifact_id is None:
        return None
    row = db.execute(
        "SELECT fork_id FROM doc_review_requests WHERE artifact_id=? AND reviewer_thread_id=? AND state='forked' "
        "AND fork_id IS NOT NULL ORDER BY created_at DESC, id DESC LIMIT 1", (artifact_id, thread_id),
    ).fetchone()
    return None if row is None else str(row[0])


def claim_running(db, thread_id: str, node_id: str, artifact_id: str | None = None) -> bool:
    """A review fork already running on this page takes its task's claim; True when it did.

    A fork started while the agent had no task for the page holds no claim until one exists; the
    task opened since is its page, so what lands there waits for the fork's release.
    """
    from doceditor import page_claims

    fork_id = running(db, thread_id, node_id, artifact_id)
    return fork_id is not None and page_claims.take(db, node_id, thread_id, page_claims.FORK, fork_id)


def route(db, thread_id: str, node_id: str, fork_id: str) -> tuple[str, bool]:
    """Routing for a review just asked on a page task its reviewer has: (holder, whether this review's
    own fork took the page). Runs in the request's write transaction."""
    from doceditor import page_claims

    for _attempt in range(2):
        claim = page_claims.holder(db, node_id)
        if claim is not None:
            return str(claim["holder"]), claim["fork_id"] == fork_id
        if page_claims.main_state(db, thread_id, node_id) == page_claims.UNRELATED:
            if page_claims.take(db, node_id, thread_id, page_claims.FORK, fork_id):
                return page_claims.FORK, True
        elif page_claims.take(db, node_id, thread_id, page_claims.MAIN):
            return page_claims.MAIN, False
    # A take is lost only to a row another writer committed first, which the re-read finds.
    raise RuntimeError(f"page claim on {node_id} was neither taken nor found")


def land(connection, request_id: str, page: str) -> None:
    """A review asked of an agent with a task for the page is routed: its own fork only on
    unrelated work, else it joins the page's task, and main hears it now when main has the page."""
    from doceditor import page_claims
    from doceditor.review_requests import hand_to_task
    from plans import public

    row = connection.execute("SELECT * FROM doc_review_requests WHERE id=?", (request_id,)).fetchone()
    holder, ours = route(connection, row["reviewer_thread_id"], page, row["fork_id"])
    if ours:
        return
    request = hand_to_task(connection, row, note=row["note"], state="handed_back", reason=PAGE_TASK,
                           keep_fork=holder != page_claims.MAIN)
    if holder == page_claims.MAIN:
        public.wake_page_review(connection, page, request)


# How a review fork's end reads in ``document.side_run.ended``, by the reason it was handed back:
# its wall time is ``out_of_time``, as a comment side run's is; a step or item limit is a failure; and a
# fork that could not get credentials or its binary never launched.
_ENDS = {USAGE_LIMIT: "usage_limit", "time_limit": "out_of_time", "interrupted": "interrupted", "limit": "failed",
         "missing_credentials": "not_started", "binary_resolution": "not_started"}


def end_how(reason: str | None, *, withdrawn: bool) -> str:
    """How a review fork ended: withdrawn by a cancel, else by its hand-back reason, else failed."""
    return "withdrawn" if withdrawn else _ENDS.get(reason or "", "failed")


def let_go(connection, row, *, reason: str | None = None, withdrawn: bool = False,
           joined: tuple | None = None) -> None:
    """A review fork that ends unfinished lets go of its page as a failed side run does: no last read,
    and the failure starts no run; at an account usage limit the page is blocked
    until the reviewer's next break. Only a withdrawn fork (``withdrawn``, set by cancel) hands
    what is open on the page task on to be routed at this release. ``row`` is the request as it
    stood before this write; a request that was not forked holds nothing. ``joined`` is (the task,
    the request as that task now holds it) when the escalation put the review on a page task the
    reviewer already had: a free reviewer hears it in the wake its page's release sends. ``reason`` is
    the escalation's: it decides how the end is recorded (``end_how``), and ``USAGE_LIMIT`` is the
    account usage limit."""
    from doceditor import health_records, page_claims

    if row["state"] != "forked" or not row["fork_id"]:
        return
    page_claims.fail_side_run(connection, str(row["fork_id"]), at_limit=reason == USAGE_LIMIT,
                              withdrawn=withdrawn, how=end_how(reason, withdrawn=withdrawn),
                              starter=health_records.started_by(row["requester_kind"]),
                              review=joined if joined is not None and joined[0] is not None else None,
                              request=row)


def open_page_task(db, row) -> str | None:
    """The reviewer's open task for the page before an escalation places the request: the task the
    request is on already, else the page's one task it would join."""
    from doceditor.page_breaks import settled
    from plans import public

    if row["node_id"] and not settled(db, str(row["node_id"])):
        return str(row["node_id"])
    return public.page_task(db, str(row["reviewer_thread_id"]), str(row["artifact_id"]))


def give_main(db, thread_id: str, node_id: str, *, wake: bool) -> None:
    """Main is given the review waiting on the page task, and hears it now when ``wake``."""
    row = waiting(db, thread_id, node_id)
    if row is None:
        return
    db.execute("UPDATE doc_review_requests SET fork_id=NULL WHERE id=?", (row["id"],))
    if wake:
        wake_main(db, node_id, row)


def give_back(db, thread_id: str, node_id: str) -> bool:
    """Main lets go of the page for unrelated work: a review it was given and has not submitted is an
    open item, so it waits on the task again with a new fork id and is routed again.
    A submitted review is done and stays. True when one went back."""
    return db.execute(
        "UPDATE doc_review_requests SET fork_id=? WHERE reviewer_thread_id=? AND node_id=? AND state='handed_back' "
        "AND reason=? AND fork_id IS NULL", (str(uuid.uuid4()), thread_id, node_id, PAGE_TASK),
    ).rowcount > 0


def main_wakes(db, thread_id: str, node_id: str) -> list:
    """Main's wakes carrying a review it was given on this page task and has not submitted, with
    ``running`` set when a running turn of main took one. No column records a review's wake: its id is
    named by the request (``plans.public.review_wake_id``), a re-wake's by that id and the dead wake."""
    from plans import public

    rows: list = []
    for request in db.execute(
        "SELECT id, requester_kind FROM doc_review_requests WHERE reviewer_thread_id=? AND node_id=? "
        "AND state='handed_back' AND reason=? AND fork_id IS NULL", (thread_id, node_id, PAGE_TASK),
    ).fetchall():
        first = public.review_wake_id(node_id, request)
        # The id is built from fixed words and ids with no GLOB wildcard in them. ``+m.thread_id`` keeps the
        # thread's index out, so the lookup is by id (the id and a prefix range), not a scan of the thread.
        rows += db.execute(
            """SELECT m.id, m.delivery_state, m.delivery_revision, m.active_turn_id, m.write_started_at,
                      t.id IS NOT NULL AS running FROM messages m
               LEFT JOIN active_turns t ON t.id=m.active_turn_id AND t.thread_id=m.thread_id AND t.status='running'
               WHERE +m.thread_id=? AND (m.id=? OR m.id GLOB ?)""",
            (thread_id, first, f"{first}-after-*"),
        ).fetchall()
    return rows


def wake_main(db, node_id: str, row, *, lead: str = "") -> str | None:
    """Wake main with the review ``row``, ``lead`` first; the wake's id, or None when none was written."""
    from doceditor.review_requests import requester_name
    from plans import public

    return public.wake_page_review(
        db, node_id, {**dict(row), "requester_display": requester_name(db, row) or "the requester"}, lead=lead)


def start_waiting(db, thread_id: str, node_id: str) -> bool:
    """A side run takes the page and a review waits there: that run is the review's own fork, in the
    review fork kind. False when another writer took the page first."""
    from doceditor import page_claims
    from doceditor.review_lifecycle import transition
    from infra.write_effects import after_commit

    row = waiting(db, thread_id, node_id)
    if row is None or not page_claims.take(db, node_id, thread_id, page_claims.FORK, str(row["fork_id"])):
        return False
    transition(db, str(row["id"]), "forked")
    request_id = str(row["id"])
    after_commit(db, lambda: start_review_run(request_id))
    return True


def start_review_run(request_id: str) -> None:
    """Submit the review fork to the app loop once the claim that names it has committed."""
    import infra.app_loop as app_loop
    from core.artifact_review_runtime import start

    app_loop.submit(start(request_id))
