"""Whether a plan wake is still worth a Turn.

A result-bearing wake is news plus the facts to act on it. If the thread it
names has nothing it could act on in that plan, a Turn started for it reads the
news and stops, which is the cost this whole recovery exists to remove.

One predicate answers that twice: when the wake is appended, so a pointless one
is never queued, and again when a Turn would claim it, so one that went stale
while it waited never starts a Turn either.

A wake about a delegated step's worker names that step and that worker. The
step reads as waiting on its worker while the worker works (matrix row D4), so
it is not work liveness would count; the wake *is* the parent's reason to act.
The same holds for the worker handed a rejected step's revision: it revises in
its own plan, whatever the parent's executor slot holds. Either wake stays
current while the step is open, carries no hold (a paused or blocked step is
not worth a Turn), and still names that worker: a wake queued by a worker that
was since replaced or released is not about the step any more. One that names the
step as its open task too outlives a hold on it, never the worker's replacement.

A notice that a task's requirements changed is worth reading only at the latest
revision: a newer edit makes it stale, whatever else would keep it current. One that
corrects a message queued just before it is current whatever is held or paused: the
message is read either way. Alone in the queue it still starts no paused agent's Turn.

The end of a step the system opened for the person (``plans.system_user_steps``)
is news to the agent whatever else its plan holds: the agent was told to end its
turn and wait for it, and with no task selected when the step opened, nothing
in the plan waits on it to be selected again.
"""

from __future__ import annotations

from plans.plan_wake import (
    ASK_RELEASED, CONDUCTOR_TASK_SETTLED, DECISION_WITHDRAWN, INTENT_REVISED, LATER_REVIEW,
    PREREQUISITE_SETTLED, REVIEW_FAILED, REVIEW_MOVED_ON, REVIEW_PASSED, TASK_CLOSED,
)

#: The continuation kind a result-bearing plan wake carries.
PLAN_WAKE = "plan_wake"
#: The kind a pause carries into a running Turn (pause contract rule 1, #1970).
PAUSE_STEER = "plan_pause_steer"
#: Every kind whose currency Plans answers.
KINDS = frozenset({PLAN_WAKE, PAUSE_STEER})
#: Wakes that report an outcome the recipient asked to hear about another
#: plan's task (#488), ask it to review its own pile of set-aside work, report
#: that a review it handed out passed (its run may have just ended), or report
#: that a question it asked went away with its source task (#3504). They are the
#: recipient's reason to act, so they stay current while its plan is active even
#: when it holds no open work a leaf projection would list.
_NEWS_WAKES = frozenset({
    CONDUCTOR_TASK_SETTLED, DECISION_WITHDRAWN, LATER_REVIEW, REVIEW_PASSED,
})
#: News of an outcome already recorded when its wake is written, which nothing sends
#: again: a question withdrawn from the person's queue, what the person decided or
#: wrote on a review, how a review ended, how a task added to another agent's plan
#: ended, or how a task one of its own waited on did. With the end of a step the
#: system opened for the person, it stays current while the owner's plan is paused,
#: whether it was sent before the pause or during it, so it is queued, starts no Turn
#: and ends as one line in the agent's digest (pause contract rule 2,
#: ``pause_authority.set_aside_while_paused``). Every other kind reports a state the
#: plan still shows when it resumes.
_KEPT_WHILE_PAUSED = frozenset({
    ASK_RELEASED, CONDUCTOR_TASK_SETTLED, DECISION_WITHDRAWN, PREREQUISITE_SETTLED,
    REVIEW_FAILED, REVIEW_MOVED_ON, REVIEW_PASSED,
})
#: What a parent hears about its worker (``delegation_notice._wake_parent``) is kept
#: the same way, all but these: a question for the parent is the step's own shown
#: cause, and resuming the parent resumes a paused worker.
_WORKER_NEWS_SHOWN_AT_RESUME = frozenset({"child_needs_input", "child_paused_itself"})


def condition(
    *, plan_id: str, kind: str, subject_id: str, revision: int,
    delegated_step_id: str | None = None,
    delegated_worker: str | None = None,
    open_node_id: str | None = None,
    with_message: bool = False,
) -> dict:
    """Return the currency condition one wake travels with."""
    details: dict[str, str | bool] = {"plan_id": plan_id}
    if with_message:
        details["with_message"] = True
    if delegated_step_id is not None:
        details["delegated_step_id"] = delegated_step_id
    if delegated_worker is not None:
        details["delegated_worker"] = delegated_worker
    if open_node_id is not None:
        details["open_node_id"] = open_node_id
    return {
        "kind": PLAN_WAKE,
        "subject_id": subject_id,
        "transition": f"{kind}:{revision}",
        "details": details,
    }


def pause_condition(*, plan_id: str, revision: int) -> dict:
    """Return the currency condition a pause travels into a running Turn with."""
    return {
        "kind": PAUSE_STEER,
        "subject_id": plan_id,
        "transition": f"paused:{revision}",
        "details": {"plan_id": plan_id},
    }


def is_current(thread_id: str, condition: dict, *, db) -> bool:
    """Return whether this thread still has work it could act on in that plan.

    Asked of the same predicate liveness uses, so a wake is never refused for
    work a liveness nudge would have counted. That matters most for a review
    this thread owns: it is actionable, and a rule built on open *tasks* alone
    would drop the wake that reports it.

    A pause is current only while the plan is still paused and a Turn is
    running to hear it. It reaches that Turn at a safe boundary; a claim that
    would *start* a Turn finds none running and cancels it, so a pause never
    starts the agent it paused (rule 2).
    """
    from plans import projections

    details = condition.get("details")
    if not isinstance(details, dict):
        return False
    plan_id = details.get("plan_id")
    if not isinstance(plan_id, str) or not plan_id:
        return False
    if condition.get("kind") == PAUSE_STEER:
        return _pause_heard(db, thread_id, plan_id)
    plan = db.execute(
        "SELECT * FROM plans WHERE id=? AND state IN ('active','paused')", (plan_id,),
    ).fetchone()
    if plan is None:
        return False
    kind, _, revision = str(condition.get("transition") or "").partition(":")
    if kind == INTENT_REVISED and _revised_since(db, str(condition.get("subject_id") or ""), revision):
        return False
    if details.get("with_message"):
        return True
    if plan["state"] == "paused":
        # Only the plan's own agent is paused with it: for anyone else the news
        # would start a Turn about work that is stopped.
        return (
            plan["owner_kind"] == "thread" and plan["owner_id"] == thread_id
            and (
                kind in _KEPT_WHILE_PAUSED
                or (is_worker_news(kind) and kind not in _WORKER_NEWS_SHOWN_AT_RESUME)
                or _person_step_ended(db, plan_id, kind, condition)
            )
        )
    if kind in _NEWS_WAKES or _person_step_ended(db, plan_id, kind, condition):
        return True
    step_id = details.get("delegated_step_id")
    worker = details.get("delegated_worker")
    node_id = details.get("open_node_id")
    if isinstance(step_id, str) and isinstance(worker, str):
        if _step_open(db, plan_id, step_id, worker, even_held=node_id == step_id):
            return True
    # A wake about one task of this plan -- one blocked for good behind
    # another plan's failed task -- is the owner's to act on while that task
    # is open, even though a blocked task is not actionable work (#1552).
    elif isinstance(node_id, str) and _node_open(db, plan_id, node_id):
        return True
    actionable, _projected = projections.actionable_leaves(
        db, plan, executor=thread_id,
    )
    return bool(actionable)


def is_worker_news(kind: str) -> bool:
    """Whether the wake tells a parent about a worker it delegated a step to."""
    return kind.startswith("child_")


def _person_step_ended(db, plan_id: str, kind: str, condition: dict) -> bool:
    """Whether the wake reports the end of a step the system opened for the person."""
    from plans import system_user_steps

    return kind == TASK_CLOSED and system_user_steps.is_person_step(
        db, plan_id, str(condition.get("subject_id") or ""),
    )


def step_news_queued(db, thread_id: str, step_id: str) -> bool:
    """Return whether its worker's news about this delegated step still waits in the thread's FIFO.

    A notice that a task's requirements changed names the step too, and is not the worker's news.
    """
    return db.execute(
        """SELECT 1 FROM messages
            WHERE thread_id=? AND delivery_state='queued' AND input_order IS NOT NULL
              AND json_extract(continuation_condition,'$.details.delegated_step_id')=?
              AND json_extract(continuation_condition,'$.transition') NOT LIKE ?
            LIMIT 1""",
        (thread_id, step_id, f"{INTENT_REVISED}:%"),
    ).fetchone() is not None


def _revised_since(db, node_id: str, revision: str) -> bool:
    """Whether the task's requirements moved on after the edit a notice reports."""
    row = db.execute("SELECT requirements_revision FROM plan_nodes WHERE id=?", (node_id,)).fetchone()
    return row is not None and int(revision) < row["requirements_revision"]


def _pause_heard(db, thread_id: str, plan_id: str) -> bool:
    """Whether that plan is still paused and this thread has a Turn running."""
    return db.execute(
        """SELECT 1 FROM plans p JOIN active_turns a ON a.thread_id=?
           WHERE p.id=? AND p.state='paused' AND a.status='running'""",
        (thread_id, plan_id),
    ).fetchone() is not None


def _node_open(db, plan_id: str, node_id: str) -> bool:
    """Whether that task is still open and unarchived in that plan."""
    from plans.node_states import _TERMINAL_STATES, in_work_sql

    row = db.execute(
        f"SELECT state FROM plan_nodes AS n WHERE id=? AND plan_id=? AND {in_work_sql('n')}",
        (node_id, plan_id),
    ).fetchone()
    return row is not None and row["state"] not in _TERMINAL_STATES


def _step_open(db, plan_id: str, step_id: str, worker: str, *, even_held: bool) -> bool:
    """Whether the step still awaits an outcome from the worker the wake names, unheld unless ``even_held``."""
    from plans import holds, projections

    step = projections.delegated_step(db, plan_id, worker)
    return (
        step is not None and step["id"] == step_id
        and (even_held or not holds.active_holds(step_id, db=db))
    )
