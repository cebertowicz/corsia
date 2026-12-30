"""A piece of work with a workflow run under it, handed on as the delegate tools hand it.

The messages are composed by the tools' own route (choose the step, then add the
task line), so a test reads what a worker would.
"""

from __future__ import annotations

from plans import mutations, service, workflow_fields
from plans.delegate_attach import choose, choose_for_send
from tests.review_settle_helpers import AUTHOR, thread
from tools.handed_task import with_task_line

GOAL = "Tell the owner whether opening on Sundays would pay for itself."
DONE = "A weekly estimate with the working shown. Leaves out customers who would only move from Saturday."
RUN_GOAL = "Estimate Sunday opening. Stay under one page."
STEPS = [
    {"id": "build", "title": "Estimate", "check": "The estimate adds up", "difficulty": "routine"},
    {"id": "review", "title": "Review", "check": "Someone else can follow it", "by": "reviewer",
     "instruction": "Redo the sums.", "difficulty": "routine"},
]
PUBLIC = [STEPS[0], {**STEPS[1], "settle": "post-findings"}]


def piece(db, owner: str = AUTHOR, *, title: str = "Sunday opening", goal: str = GOAL, done: str = DONE):
    """The plain phase that holds one piece of work in ``owner``'s plan."""
    plan = service.ensure_plan("thread", owner, db=db)
    return service.add_node(
        plan.id, kind="phase", title=title, acceptance_criteria=done, intent=goal, db=db,
    )


def run(db, *, parent=None, owner: str = AUTHOR, goal: str | None = RUN_GOAL, steps=STEPS, inherits=None):
    """A workflow run and its steps by id; a nested run's steps are listed beside them."""
    plan = service.ensure_plan("thread", owner, db=db)
    phase = service.add_node(
        plan.id, kind="phase", title="Estimate run", acceptance_criteria="The run is done", intent=goal,
        intent_node_id=inherits, parent_id=None if parent is None else parent.id,
        workflow_ref="general-work", workflow_version="v1", db=db,
    )
    found: dict[str, str] = {}

    def note(listed) -> None:
        for entry in listed:
            found[entry["title"]] = entry["id"]
            note(entry.get("steps", ()))

    note(workflow_fields.build_run(db, phase, steps, causing_executor=owner))
    db.commit()
    return phase, found


def task(db, *, owner: str = AUTHOR, parent_id: str | None = None, title: str = "Count the tills", **fields) -> str:
    plan = service.ensure_plan("thread", owner, db=db)
    node = service.add_node(
        plan.id, kind="task", title=title, acceptance_criteria=f"{title}: done", parent_id=parent_id, db=db, **fields,
    )
    db.commit()
    return node.id


def attach(db, node_id: str, worker: str, *, sender: str = AUTHOR, version: str | None = None) -> None:
    thread(db, worker, spawned_by=sender)
    mutations.attach_spawned_thread(node_id, worker, db=db, version=version)
    db.commit()


def message(db, node_id: str, *, sender: str = AUTHOR, worker: str | None = None) -> str:
    """The first message a new worker, or the reused ``worker``, gets with this task."""
    if worker is None:
        step = choose(sender, node_id, db=db)
    else:
        step = choose_for_send(sender, worker, node_id, db=db)
    return with_task_line("Go.", step, sender)


def asked_lines(node, *, goal: str = GOAL, done: str = DONE) -> str:
    return f"What was asked (revision {node.requirements_revision}): {goal}\nDone when: {done}"


def run_lines(goal: str = RUN_GOAL, revision: int = 1) -> str:
    return (
        f"\n\nThe workflow's own goal (revision {revision}): {goal}\n\n"
        '"What was asked" and "Done when" are the task\'s: they win where the workflow\'s own goal '
        "conflicts. A condition only in the workflow's own goal still applies; name it in your result."
    )


AS_OF = (
    "\n\nThis is as of hand-over. plan_read on your task returns what was asked as it is now: where the two differ, "
    "go by the read."
)


def _dated(asked: str) -> str:
    """``asked`` as a message carries it: a copy says when it is from, a line that names the read has no need to."""
    return asked + AS_OF if asked.startswith("What was asked (revision ") else asked


def helper_text(node_id: str, title: str, asked: str, *, whole: str | None, sender: str = AUTHOR) -> str:
    """The whole message a helper gets; ``whole`` is the piece's title when the task is a part of it."""
    part = "" if whole is None else (
        f'\n\nThese are for the whole piece of work, "{whole}". Your result has to meet every line your part '
        "touches."
    )
    return (
        f'Go.\n\nYour plan task: "{title}" ({node_id}).\n\n{_dated(asked)}{part}\n\n'
        f"Before you start, read your task with plan_read(thread_id='{sender}', node_id='{node_id}'). For a "
        "workflow step it returns the step's instruction and check, and its standards: read each standards file "
        "whose text is not included."
    )


def plain_line(node_id: str, title: str, sender: str = AUTHOR) -> str:
    """The task line as it was before what was asked travelled with the work."""
    return (
        f'Your plan task: "{title}" ({node_id}). Read its intent and acceptance criteria with '
        f"plan_read(thread_id='{sender}', node_id='{node_id}') before you start, and again if you're told it changed."
    )


def reviewer_head(asked: str) -> str:
    """The reviewer's whole brief for the ``review`` step of ``STEPS``."""
    return (
        'You are the reviewer for the workflow step "Review". Judge the work against this step and what was asked, '
        f"not against how its author describes it.\n\n{_dated(asked)}\n\n"
        "The step's check, as of hand-over: Someone else can follow it\n\nHow to review: Redo the sums.\n\n"
        "When you finish, submit your plan task with request_review and verdict 'pass' or 'fail', with your findings "
        "in evidence, worst first. The verdict settles the review; you change nothing yourself."
    )


def reviewer_text(node_id: str, asked: str, sender: str = AUTHOR) -> str:
    return (
        f"{reviewer_head(asked)}\n\n{plain_line(node_id, 'Review', sender)}\n\n"
        "From the author, to help you find the work (where it is, what changed); it is not what you judge "
        "against:\n\nGo."
    )


def seeded(db, worker: str) -> str | None:
    """The description of the review task a hand-over put in this worker's own plan."""
    row = db.execute(
        "SELECT n.description FROM plan_nodes n JOIN plans p ON p.id=n.plan_id "
        "WHERE p.owner_id=? AND n.title LIKE 'Review: %' ORDER BY n.rowid DESC LIMIT 1", (worker,),
    ).fetchone()
    return None if row is None else row["description"]
