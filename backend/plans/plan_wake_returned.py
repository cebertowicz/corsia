"""Compose the bounded parent wake for a returned delegated worker."""

from __future__ import annotations


def notify(
    db, *, node_id: str, child_plan_id: str, worker_thread_id: str, reply: str = "",
    note: str | None = None,
) -> str | None:
    """Tell the parent its delegated work has returned and name the result to judge.

    One wake per attachment epoch: the harvest that calls this fires once per
    epoch. It carries the worker's steps, each one's state, the evidence it was
    put up for review with and the result artifacts that evidence names, so no
    second harvest is needed to learn the outcome. Bulky evidence stays where
    it is; the parent retrieves it when verification needs it. The wake is
    bounded like every default read: at most ``RETURNED_STEPS_MAX`` steps in
    plan order, titles and evidence cut to their byte caps, and a truthful
    ``omitted_count`` for the rest -- the child's plan is one read away. What was
    asked comes with it, to judge the return against (``plans.asked``).

    Returns the accepted input's id, or None when the parent could not take
    it (no model, a paused plan, or nothing left to act on). The harvest is one unit with
    this wake: a return the parent cannot take is not harvested yet, and
    waits, whole, for a later sweep.
    """
    from plans import asked, delegation_harvest, delegation_reply, plan_wake, review_evidence, service
    from plans.close_next_bounds import REVISION_BRIEF_MAX_BYTES, bounded, title as bounded_title
    from prompts import plan_wakes as wakes

    node = plan_wake._node(db, node_id)
    plan = service._plan_row(db, node["plan_id"])
    if plan["owner_kind"] != "thread" or plan["state"] == "paused":
        return None
    leaves = delegation_harvest.return_rows(
        db, child_plan_id, delegation_harvest.attached_since(db, node_id),
    )
    steps = [delegation_reply.reply_step(reply)] if reply and not leaves else []
    for leaf in leaves[:plan_wake.RETURNED_STEPS_MAX]:
        evidence = review_evidence.latest(
            leaf["id"], requirements_revision=leaf["requirements_revision"], db=db,
        )
        said = _close_reason(db, leaf) if evidence is None else evidence["evidence"]
        steps.append({
            "id": leaf["id"],
            "title": bounded_title(str(leaf["title"])),
            "state": leaf["state"],
            "evidence": None if said is None else bounded(
                str(said), plan_wake.RETURNED_EVIDENCE_MAX_BYTES,
            ),
            "artifact_ids": [] if evidence is None else list(evidence["artifact_ids"]),
        })
    from plans.withheld_projection import for_thread

    owner = str(plan["owner_id"])
    steps = for_thread(steps, recipient=owner, owner=worker_thread_id, db=db)
    against = asked.beside(db, node_id, holder=owner, max_bytes=REVISION_BRIEF_MAX_BYTES)
    line = wakes.CHILD_RETURNED_AGAINST_ASKED if against else wakes.WAKE_CHILD_RETURNED
    return plan_wake.append(
        db,
        recipient=owner,
        kind=plan_wake.CHILD_RETURNED,
        subject_id=node_id,
        revision=int(node["revision"]),
        plan_id=str(plan["id"]),
        content=plan_wake.with_next(
            db, str(plan["id"]), owner,
            line.format(title=str(node["title"]))
            + ("" if note is None else f" {note}"),
            returned={
                "child_plan_id": child_plan_id,
                "worker_thread_id": worker_thread_id,
                "steps": steps,
                "omitted_count": max(0, len(leaves) - plan_wake.RETURNED_STEPS_MAX),
                "total_count": len(leaves) or len(steps),
            },
            **against,
        ),
        delegated_step_id=node_id,
        delegated_worker=worker_thread_id,
    )


def _close_reason(db, leaf) -> str | None:
    """A closed step's whole content is why it closed; that is its evidence."""
    from plans import closure

    return closure.settled_reasons(db, [leaf]).get(str(leaf["id"]))
