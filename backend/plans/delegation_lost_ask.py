"""Tell a parent that its own message never ran, while its worker goes on to the next one."""
from __future__ import annotations


def notify_ask_not_run(connection, thread_id: str, *, turn_id: str, error: str) -> None:
    """Wake the parent once for a Turn that ended the parent's own input ``failed``.

    For a worker whose next Turn is already claimed: it has not stopped, so ``notify_turn_error``
    would say something false, and that next Turn cannot answer for a message it never received.
    The Turn is the identity, so this never stands in for a later notice that the worker stopped.
    """
    from infra.failed_wake_surface import child_failure_reported
    from infra.plan_limit_continue import rerun_queued
    from infra.thread_confinement import ChildOutput
    from plans.delegation_notice import _wake_parent
    from plans.delegation_turn_end import parent_waiting
    from prompts import plan_wakes as text

    plan = connection.execute(
        "SELECT id FROM plans WHERE owner_kind='thread' AND owner_id=?", (thread_id,),
    ).fetchone()
    delegation = parent_waiting(connection, str(plan["id"])) if plan is not None else None
    if delegation is None:
        return
    parent_plan_id, worker = delegation
    lost = [str(row["id"]) for row in connection.execute(
        """SELECT m.id FROM messages AS m JOIN plans AS p ON p.id=?
           WHERE m.active_turn_id=? AND m.delivery_state='failed' AND json_valid(m.metadata)
             AND json_extract(m.metadata,'$.from_thread')=p.owner_id
           ORDER BY m.input_order""",
        (parent_plan_id, turn_id),
    )]
    if not lost or child_failure_reported(connection, parent_plan_id, turn_id, ()):
        return
    if rerun_queued(turn_id, db=connection):
        return  # its one re-run is queued: the re-run answers
    _wake_parent(
        connection, parent_plan_id, worker, kind="child_turn_errored",
        template=text.CHILD_ASK_NOT_RUN, subject_id=f"{worker}:{turn_id}", child_plan_id=str(plan["id"]),
        error=ChildOutput.read(connection, worker).error(error), extra={"failed_message_ids": lost},
    )
