"""Compose the wake that hands rejected work back to whoever revises it."""

from __future__ import annotations


def notify(
    db, node_id: str, *, recipient: str, feedback: str, worker_step_id: str | None = None,
) -> str | None:
    """Tell the revision holder it was rejected and name its worker step.

    Criteria and feedback travel whole up to their ceiling because a worker
    cannot read its parent's node alone (#2835). What was asked travels beside
    them whole only where the finished wake stays under that ceiling
    (``plans.asked``). The wake remains current while the revision is the
    worker's open, unheld step (#1731).
    """
    from plans import asked, handoff_brief, plan_wake, service
    from plans.close_next_bounds import REVISION_BRIEF_MAX_BYTES as cap, title as bounded_title
    from prompts import plan_wakes as wakes

    with service._connection(db) as connection:
        node = plan_wake._node(connection, node_id)
        own_plan = service.ensure_plan("thread", recipient, db=connection)
        to_worker = node["spawned_thread_id"] == recipient
        field = handoff_brief.bounded_field(connection, node, own_plan.id)
        who = {"worker": recipient, "reader": recipient} if to_worker else {"holder": recipient}
        against, shorter = asked.beside_forms(connection, node_id, in_hand=True, **who)
        return plan_wake.append(
            connection,
            recipient=recipient,
            kind=plan_wake.REVISION_REQUESTED,
            subject_id=node_id,
            revision=int(node["revision"]),
            plan_id=str(node["plan_id"]),
            delegated_step_id=node_id if to_worker else None,
            delegated_worker=recipient if to_worker else None,
            content=plan_wake.with_next(
                connection, own_plan.id, recipient,
                (wakes.REVISION_WORKER_STEP if worker_step_id
                 else wakes.WAKE_REVISION_REQUESTED).format(
                    title=str(node["title"]), worker_step_id=worker_step_id, revision_id=node_id,
                ),
                revision={
                    "node_id": node_id,
                    "worker_step_id": worker_step_id,
                    "revision": int(node["revision"]),
                    "title": bounded_title(str(node["title"])),
                    "acceptance_criteria": field(
                        str(node["acceptance_criteria"]), cap, what="criteria",
                    ),
                    "feedback": field(feedback, cap, what="feedback"),
                },
                shorter=shorter,
                **against,
            ),
        )
