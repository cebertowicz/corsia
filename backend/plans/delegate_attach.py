"""Which plan task a new delegated worker takes over, and handing it over.

A worker takes over the caller's current task unless the caller names another
task or ``none``, so its result returns through the plan rather than as a bare
chat message.

The task is chosen *before* the worker is spawned, so a request naming a task
that cannot be handed over is refused with nothing started. The hand-over runs
*after*, through the one attach path (``attach_spawned_thread`` behind
``boundary.mutate``), so it is receipted, woken and released exactly as a
hand attach is: the task leaves the caller's slot and the worker's result
returns through it for review.

A worker the caller already started is reused the same way through
``delegate_send``, but only for a task the caller names: a send is often just
a question, so it never takes the caller's current task by default.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from plans import automated_mutation_keys, selection_validity, service
from plans.boundary import PlanActor, mutate
from plans.close_next_bounds import REVISION_BRIEF_MAX_BYTES
from plans.delegation import has_open_structured_attachment
from plans.errors import PlanInputError
from plans.node_states import _TERMINAL_STATES, in_work_sql

#: The ``plan_node_id`` value that keeps the caller's task with the caller.
KEEP = "none"

ATTACHED = (
    "This worker took over your task '{title}' ({node_id}): the task left your"
    " slot, and the worker's result comes back through it for your review. To"
    " keep a task yourself next time, pass plan_node_id='none'."
)
NO_TASK = (
    "Not on your plan: you had no current task, so the result arrives as a"
    " chat message. Pass plan_node_id to hand it one of your tasks."
)
KEPT = (
    "Not on your plan (plan_node_id='none'): you keep your task, and the"
    " result arrives as a chat message."
)
SEND_UNATTACHED = (
    "Not on your plan: this worker has no open task, so its reply arrives as a"
    " chat message. To have it return through a task, pass plan_node_id with"
    " your next send, or plan_update attach_spawned_thread, spawned_thread_id"
    " {child}."
)
NOT_ATTACHED = (
    "The worker did not take over '{title}': {error}. Attach it"
    " yourself with plan_update attach_spawned_thread, spawned_thread_id"
    " {child}, or close the task if it no longer applies."
)


#: What a worker handed a reviewer step reads first, written from the plan, not by the author,
#: when the message leaves out what the whole piece of work was asked (``plans.asked``).
REVIEWER_BRIEF = (
    'You are the reviewer for the workflow step "{title}". Judge the work against this step and '
    "what was asked, not against how its author describes it.\n\nWhat was asked: {intent}\n\n"
    "The step's check, as of hand-over: {check}"
)
REVIEWER_HOW = "\n\nHow to review: {instruction}"
#: How a reviewer whose verdict settles the step reports it: told here, at hand-over, not in every turn's tool schema.
REVIEWER_VERDICT = (
    "\n\nWhen you finish, submit your plan task with request_review and verdict 'pass' or 'fail', "
    "with your findings in evidence, worst first. The verdict settles the review; you change nothing yourself."
)
#: The author's own message, kept as help in finding the work.
AUTHOR_NOTE = (
    "From the author, to help you find the work (where it is, what changed); "
    "it is not what you judge against:\n\n{message}"
)


@dataclass(frozen=True)
class Step:
    """The plan task a worker will take over, or already took on a send retry.

    ``brief`` is a reviewer step's own brief, set on every hand-over of it and left out
    of a send to a worker already on it that was given it.
    ``task_line`` names a helper's task with what was asked (``plans.asked``), left out the
    same way; None leaves the line that only names the task. ``requirements_revision`` is the task's own
    when it was chosen: its line names the task and does not quote it.
    """

    plan_id: str
    node_id: str
    title: str
    already_attached: bool = False
    brief: str | None = None
    task_line: str | None = None
    requirements_revision: int | None = None

    def lead(self, message: str, task_line: str) -> str:
        """The worker's message with the system's ``task_line`` outside the author's text.

        A reviewer step reads its brief, then the task line, then the author's text as a
        note, so the pointer to the live plan read is never part of what the author wrote.
        """
        if self.brief is None:
            return f"{message}\n\n{task_line}"
        return f"{self.brief}\n\n{task_line}\n\n{AUTHOR_NOTE.format(message=message)}"


def kept(requested: Any) -> bool:
    """Whether the caller asked to keep its task (``plan_node_id='none'``)."""
    return isinstance(requested, str) and requested.strip().lower() == KEEP


def choose(parent_thread_id: str, requested: Any, *, db=None) -> Step | None:
    """Return the task the new worker takes over, or None to start it unattached.

    ``requested`` is the caller's ``plan_node_id``: omitted means its current
    task, if it holds one; ``none`` means keep it. A named task that cannot be
    handed over raises ``PlanInputError`` so nothing is spawned.
    """
    if kept(requested):
        return None
    with service._connection(db) as connection:
        return _choose(connection, parent_thread_id, requested)


def _choose(
    db, parent_thread_id: str, requested: Any, *, attached_worker: str | None = None,
) -> Step | None:
    from plans import review_settle_script

    wanted = requested.strip() if isinstance(requested, str) else None
    plan = db.execute(
        "SELECT id FROM plans WHERE owner_kind='thread' AND owner_id=?",
        (parent_thread_id,),
    ).fetchone()
    if wanted:
        node = plan and db.execute(
            "SELECT * FROM plan_nodes WHERE id=? AND plan_id=?", (wanted, plan["id"]),
        ).fetchone()
        if not node:
            raise PlanInputError(
                f"plan_node_id {wanted} is not a task in your plan; pass one of"
                " your task ids, 'none', or omit it for your current task"
            )
        _require_open(node, attached_worker=attached_worker)
        already = (
            attached_worker is not None and node["spawned_thread_id"] == attached_worker
            and not review_settle_script.awaits_new_hand_over(db, node)
        )
        return _step(db, node, parent_thread_id, attached_worker, already_attached=already)
    if plan is None:
        return None
    current = selection_validity.attributed_selection(db, parent_thread_id)
    if current is None:
        return None
    node = db.execute(
        "SELECT * FROM plan_nodes WHERE id=?", (current["node_id"],),
    ).fetchone()
    return _step(db, node, parent_thread_id, None) if node["spawned_thread_id"] is None else None


def _checked_by_reviewer(db, node) -> bool:
    """Whether ``node`` is a workflow step another agent checks."""
    from plans import workflow_fields

    return (
        node["workflow_step"] is not None
        and workflow_fields.creation_payload(db, str(node["id"])).get("workflow_by") == "reviewer"
    )


def _reviewer_brief(
    db, node, *, worker: str | None = None, reader: str | None = None,
    asked_max_bytes: int = REVISION_BRIEF_MAX_BYTES,
) -> str | None:
    """The brief of a workflow step another agent checks, from the step and what was asked.

    The check comes from the plan so the reviewer does not inherit the author's
    framing of the work. None for any other task. What was asked is the whole piece
    of work's (``plans.asked``), named by its read past ``asked_max_bytes``; where
    this message leaves that out, the brief carries the run's intent alone.
    """
    from plans import asked, handoff_brief, intent_creation, workflow_fields

    if not _checked_by_reviewer(db, node):
        return None
    brief = asked.reviewer_brief(db, node, worker=worker, reader=reader, max_bytes=asked_max_bytes)
    if brief is None:
        source = intent_creation.canonical(db, str(node["id"]))
        brief = REVIEWER_BRIEF.format(
            title=node["title"], intent=source["intent"] or source["title"], check=node["acceptance_criteria"],
        )
    if node["description"]:
        # The worker reads from its own plan, never the step's, so a cut names the step's thread.
        field = handoff_brief.bounded_field(db, node, own_plan_id="")
        brief += REVIEWER_HOW.format(
            instruction=field(str(node["description"]), REVISION_BRIEF_MAX_BYTES, what="description"),
        )
    from plans import review_settle

    # Every review step's reviewer hands in a verdict, including one its settle script settles.
    if review_settle.review_step(workflow_fields.creation_payload(db, str(node["id"]))):
        brief += REVIEWER_VERDICT
    return brief


def _require_open(node, *, attached_worker: str | None = None) -> None:
    if node["archived_at"] is not None or node["state"] in _TERMINAL_STATES:
        raise PlanInputError(
            f"task {node['id']} is finished; a new worker cannot take it over"
        )
    if (
        node["spawned_thread_id"] is not None
        and node["spawned_thread_id"] != attached_worker
    ):
        raise PlanInputError(
            f"task {node['id']} already has worker {node['spawned_thread_id']};"
            " use plan_update replace_spawned_thread to hand it to another"
        )


def is_doing_open_step(db, thread_id: str, node_id: str) -> bool:
    """Whether ``thread_id`` is the worker on this workflow step, not yet returned or settled."""
    return db.execute(
        "SELECT 1 FROM plan_nodes n WHERE n.id=? AND n.spawned_thread_id=? AND n.workflow_step IS NOT NULL"
        f" AND n.state IN ('pending','active') AND {in_work_sql('n')}",
        (node_id, thread_id),
    ).fetchone() is not None


def read_call(sender: str, node_id: str) -> str:
    """The read every message that hands ``sender``'s task to a worker names."""
    return f"plan_read(thread_id='{sender}', node_id='{node_id}')"


def _step(db, node, sender: str, worker: str | None, *, already_attached: bool = False) -> Step:
    """``node`` as ``sender`` hands it to ``worker``, None when that worker is not started yet.

    A reviewer is told what was asked in its brief, any other worker in its task line. A
    worker already on it that was given it then, and told of each change since, is not told again.
    """
    from plans import asked, plan_wake_missed

    brief = task_line = None
    if not _checked_by_reviewer(db, node):
        task_line = asked.task_line(db, node, sender=sender, worker=worker)
    else:
        brief = _reviewer_brief(db, node, worker=worker, reader=sender)
    words = brief or task_line
    if already_attached and worker and words and plan_wake_missed.given(
        db, node, worker, words, read=read_call(sender, str(node["id"])),
    ):
        brief = task_line = None
    return Step(
        str(node["plan_id"]), str(node["id"]), str(node["title"]), already_attached, brief, task_line,
        int(node["requirements_revision"]),
    )


def choose_for_send(
    parent_thread_id: str, child_thread_id: str, requested: Any, *, db=None,
) -> Step | None:
    """Return the named task a reused worker takes over, or None to attach nothing.

    Only a task the caller names is handed over, and only to a worker it
    started that holds no other open task; anything else raises
    ``PlanInputError`` so nothing is sent. A worker already on the task takes it
    over again only when its review is left with nothing to settle it
    (``review_settle_script.awaits_new_hand_over``).
    """
    wanted = requested.strip() if isinstance(requested, str) else ""
    if not wanted or kept(wanted):
        return None
    with service._connection(db) as connection:
        child = connection.execute(
            "SELECT spawned_by FROM threads WHERE id=?", (child_thread_id,),
        ).fetchone()
        if child is None or child["spawned_by"] != parent_thread_id:
            raise PlanInputError(
                f"plan_node_id hands a task only to a worker you started;"
                f" {child_thread_id} is not one. Send without plan_node_id"
            )
        step = _choose(
            connection, parent_thread_id, wanted, attached_worker=child_thread_id,
        )
        if step is None or step.already_attached:
            return step
        if has_open_structured_attachment(child_thread_id, besides=step.node_id, db=connection):
            raise PlanInputError(
                f"worker {child_thread_id} still holds an open task; settle or"
                " close it before handing it another, or send without plan_node_id"
            )
        return step


def step_in_hand(worker: str, *, db=None) -> tuple[Step, str] | None:
    """The open task ``worker`` was handed, as a message to it now would name it, and whose plan it is in."""
    from plans import delegation

    with service._connection(db) as connection:
        node = delegation.handed_task(worker, db=connection)
        if node is None:
            return None
        sender = str(service._plan_row(connection, node["plan_id"])["owner_id"])
        return _step(connection, node, sender, worker, already_attached=True), sender


def send_note(parent_thread_id: str, child_thread_id: str, *, db=None) -> str | None:
    """Say so when a send to the caller's own worker will return as chat."""
    with service._connection(db) as connection:
        child = connection.execute(
            "SELECT spawned_by FROM threads WHERE id=?", (child_thread_id,),
        ).fetchone()
        if child is None or child["spawned_by"] != parent_thread_id:
            return None
        if has_open_structured_attachment(child_thread_id, db=connection):
            return None
        return SEND_UNATTACHED.format(child=child_thread_id)


def as_handed_now(db, step: Step, sender: str, worker: str) -> Step | None:
    """``step`` read again as ``sender`` hands it to ``worker`` in this write; None when it cannot be read."""
    from plans import asked

    return asked.or_today(step.node_id, lambda: _step(db, service._node_row(db, step.node_id), sender, worker))


def hand_over(
    step: Step, child_thread_id: str, parent: dict, *, via: str = "delegate_task", db=None,
    version: str | None = None,
):
    """Attach the worker to ``step`` as the caller, through the one attach path."""
    with service._connection(db) as connection:
        return _hand_over(connection, step, child_thread_id, parent, via, version)


def _hand_over(db, step: Step, child_thread_id: str, parent: dict, via: str, version: str | None):
    revision = db.execute(
        "SELECT revision FROM plan_nodes WHERE id=?", (step.node_id,),
    ).fetchone()["revision"]
    params: dict = {
        "node_id": step.node_id,
        "expected_revision": int(revision),
        "spawned_thread_id": child_thread_id,
    }
    from plans import review_settle_script

    # The boundary decides whether this step needs a version; a blank one names none,
    # and is left out so it reads there as absent, not as a malformed field.
    named = review_settle_script.named_version(version)
    if named is not None:
        params["version"] = named
    return mutate(
        step.plan_id,
        "attach_spawned_thread",
        params,
        actor=PlanActor(
            thread_id=str(parent["id"]),
            user_id=str(parent["user_id"] or ""),
            project_id=parent.get("project_id"),
        ),
        provenance=f"tool.{via}",
        mutation_id=automated_mutation_keys.attach(via, child_thread_id, step.node_id, int(revision)),
        db=db,
    )


def plan_task(step: Step | None, *, requested: Any, child_thread_id: str,
              error: str | None = None) -> dict[str, Any]:
    """The ``plan_task`` field of the delegate_task result: what happened and what to do."""
    if step is None:
        return {"attached": False, "note": KEPT if kept(requested) else NO_TASK}
    if error is not None:
        return {
            "attached": False, "node_id": step.node_id,
            "note": NOT_ATTACHED.format(
                title=step.title, error=error, child=child_thread_id,
            ),
        }
    return {
        "attached": True, "node_id": step.node_id, "title": step.title,
        "note": ATTACHED.format(title=step.title, node_id=step.node_id),
    }
