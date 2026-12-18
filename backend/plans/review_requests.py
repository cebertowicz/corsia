"""Plans-owned lifecycle for trusted document-review requests."""
from __future__ import annotations

from infra.write_effects import after_commit
from plans import boundary_after, closure, notifications, review_evidence, service
from plans.plan_write import transaction
from plans.review_request_framing import (
    OPEN_INPUT_DELIVERY_NOTE, REVIEW_PROVENANCE, STOPPED_DELIVERY_NOTE, WITHDRAWN_WHILE_OPEN_NOTE, note_block,
)


def _notify(db, plan_id: str) -> None:
    after_commit(db, lambda: notifications.notify_after_commit((plan_id,), db=db))


def append_review_note(db, node_id: str, request) -> None:
    """Append the fixed provenance label without changing the review's scope."""
    with transaction(db) as connection:
        node_id = _current(connection, node_id)
        node = service._node_row(connection, node_id)
        text = f"{node['description']}\n\n{note_block(request)}"
        service.touch_node(connection, node_id, description=text)
        service._event(connection, node_id, "review_request_note_appended", actor_id=None,
                       provenance=REVIEW_PROVENANCE, payload={"request_id": request["id"]})
        _notify(connection, node["plan_id"])


def settle_review_node(db, node_id: str, *, evidence: str, provenance: str, others_open: bool = False) -> None:
    """Record deterministic delivery evidence and legally accept once, atomically.

    ``others_open``: the caller read, in this same write transaction, that the task
    still holds unanswered comments or another open review (it is the page's one
    task). The review then ends alone: the task gets the evidence as a note and
    stays open for what it still holds.
    """
    with transaction(db) as connection:
        settle_node(connection, node_id, evidence=evidence, provenance=provenance,
                    verified_by="system:document.review_request",
                    stopped_note=STOPPED_DELIVERY_NOTE, stopped_event="review_delivered_while_stopped",
                    others_open=others_open)


def settle_node(connection, node_id: str, *, evidence: str, provenance: str, verified_by: str,
                stopped_note: str, stopped_event: str, others_open: bool = False,
                executor_hears_elsewhere: bool = False) -> None:
    """Record evidence on a delivery's task and accept it once, inside the caller's transaction.

    It settles the task's latest revision. A finished task stays as it is. A stopped one
    (a paused plan, a hold, or a watch its owner armed) gets ``stopped_note`` (formatted
    with the evidence) and a ``stopped_event`` instead, once per distinct evidence, and
    never raises; the watch is left exactly as its owner armed it. Otherwise, with
    ``others_open``, the task gets the open-input note and stays open, also once per
    distinct evidence. ``executor_hears_elsewhere`` skips only the closed wake
    (``boundary_after.after_transition``).
    """
    node_id = _current(connection, node_id)
    node = service._node_row(connection, node_id)
    if node["state"] in service._TERMINAL_STATES:
        return
    # An armed watch stops the task the same way a hold does: acceptance refuses one
    # under exactly these conditions (review_verification._require_no_active_causes),
    # so it is read only where no hold has already stopped it.
    stopped = review_evidence.stop_reason(connection, node) is not None or connection.execute(
        """SELECT 1 FROM expected_event_watches
           WHERE plan_node_id=? AND status='armed' LIMIT 1""",
        (node["id"],),
    ).fetchone() is not None
    if stopped:
        # A paused plan or a held step stays as the user left it, so nothing
        # settles it now or later: its owner finishes it after resume (pause
        # contract S26). The note replaces the framing's "settles by itself"
        # promise. Raising here would roll back every other document's delivery.
        _note_once(connection, node, stopped_note.format(evidence=evidence), stopped_event,
                   "evidence", evidence, provenance)
        return
    if others_open:
        # The page's one task still holds what others are owed; accepting it
        # would close those too. Whichever input finishes last accepts it.
        _note_once(connection, node, OPEN_INPUT_DELIVERY_NOTE.format(evidence=evidence),
                   "review_delivered_while_open", "evidence", evidence, provenance)
        return
    if node["state"] == "pending":
        # A rejection's revision starts pending; comments delivered before the
        # reviewer picks it up still answer the review. Activate, submit and
        # accept must stay in this one transaction: the active state never
        # commits on its own, and a refused submit rolls the activation back.
        # Admission is deliberately not used: selecting the revision would push
        # out the reviewer's current task only to settle it at once. Structured
        # Plans approved this attempt-less pending -> active step for review
        # settlement (corsia#79 at ec416332) and for feedback-batch settlement
        # (cebertowicz/corsia#1249 at 34a64f69c).
        service._transition(connection, node_id, "active", actor_id=None,
                            provenance=provenance, verification_result=None, verified_by=None)
    review_evidence.submit(node_id, evidence=evidence, expected_revision=None,
                           actor_id=None, provenance=provenance, db=connection)
    service._transition(connection, node_id, "accepted", actor_id=None,
                        provenance=provenance, verification_result="passed",
                        verified_by=verified_by)
    boundary_after.after_transition(node_id, "accepted", {
        "db": connection, "actor_id": None, "provenance": provenance,
    }, executor_hears_elsewhere=executor_hears_elsewhere)
    _notify(connection, node["plan_id"])


# A comment side run's clean end settles its page task when nothing there is owed (doceditor.page_claims).
SIDE_RUN_PROVENANCE = "document.side_run"
SIDE_RUN_STOPPED_NOTE = (
    "Your side run answered everything on {page}, but this task was paused or held at the time, "
    "so it wasn't marked done. Mark it done when it resumes."
)


def settle_side_run_node(db, node_id: str, *, page: str) -> bool:
    """Accept the page task as a plan write joined to the side run's release transaction (it commits with
    the release, and marks the plan's status owed like every plan write); True when it is now finished."""
    # settle_node fills in {evidence} only, so the page's own braces are kept as written.
    note = SIDE_RUN_STOPPED_NOTE.format(page=page.replace("{", "{{").replace("}", "}}"))
    with transaction(db) as connection:
        settle_node(connection, node_id, provenance=SIDE_RUN_PROVENANCE, stopped_note=note,
                    evidence=f"A side run answered every comment and checked every edit on {page}.",
                    verified_by="system:document.side_run", stopped_event="side_run_settle_while_stopped",
                    executor_hears_elsewhere=True)
        return service._node_row(connection, _current(connection, node_id))["state"] in service._TERMINAL_STATES


def append_note_once(db, node_id: str, text: str, *, event: str, key: str, value: str, provenance: str) -> None:
    """Append a note to an open task through the notes' one path, once per ``value``.

    The append advances the node's revision (``touch_node``), so an edit made from an older read
    conflicts rather than overwriting the note. A finished task is left as it is.
    """
    with transaction(db) as connection:
        node = service._node_row(connection, _current(connection, node_id))
        if node["state"] in service._TERMINAL_STATES:
            return
        _note_once(connection, node, text, event, key, value, provenance)


def note_review_withdrawn(db, node_id: str, request) -> None:
    """Tell the page's task that one review in it was withdrawn, once per request; only appends.

    For a cancel that leaves other input open on the task: the review's framing
    stays in the description (other text there may be the agent's own), so the
    note says to skip it.
    """
    with transaction(db) as connection:
        node = service._node_row(connection, _current(connection, node_id))
        if node["state"] in service._TERMINAL_STATES:
            return
        text = WITHDRAWN_WHILE_OPEN_NOTE.format(
            requester=request["requester_display"], time=request["created_at"],
        )
        _note_once(connection, node, text, "review_withdrawn_while_open", "request_id",
                   request["id"], REVIEW_PROVENANCE)


def _note_once(connection, node, text: str, event: str, key: str, value: str, provenance: str) -> None:
    """Append ``text`` and record ``event`` with ``{key: value}``; the same value again adds nothing."""
    if connection.execute(
        "SELECT 1 FROM plan_node_events WHERE node_id=? AND event=? "
        "AND json_extract(payload_json,'$.' || ?)=? LIMIT 1",
        (node["id"], event, key, value),
    ).fetchone():
        return
    service.touch_node(connection, node["id"], description=f"{node['description']}\n\n{text}")
    service._event(connection, node["id"], event, actor_id=None,
                   provenance=provenance, payload={key: value})
    _notify(connection, node["plan_id"])


def _current(db, node_id: str) -> str:
    """The review's latest revision.

    A rejection hands the reviewer a revision (a new node linked through
    ``follow_up_of`` with a ``revision_created`` event), so a review is the
    chain of revisions, and every review effect applies to its latest one.
    An archived revision is skipped, so the chain stops at the rejected node:
    the review then reads as ended at the rejection, and settle and close
    become no-ops.
    """
    from plans.rejection import _revision_of

    current = node_id
    while (revision := _revision_of(db, current)) is not None:
        current = revision[0].id
    return current


def review_is_open(db, node_id: str) -> bool:
    """Whether the review's latest revision is still unfinished.

    The one answer to "is this review still open"; request rows never store it.
    """
    return service._node_row(db, _current(db, node_id))["state"] not in service._TERMINAL_STATES


def close_review_node(
    db, node_id: str, *, reason: str, provenance: str = REVIEW_PROVENANCE,
) -> None:
    """Close through the ordinary Plans guards, releasing and reconciling its slot."""
    with transaction(db) as connection:
        node_id = _current(connection, node_id)
        node = service._node_row(connection, node_id)
        if node["state"] in service._TERMINAL_STATES:
            return
        closure.close_node(node_id, reason=reason, actor_id=None,
                           provenance=provenance, db=connection)
        boundary_after.after_transition(node_id, "closed", {
            "db": connection, "actor_id": None, "provenance": provenance,
        })
        _notify(connection, node["plan_id"])
