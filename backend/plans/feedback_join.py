"""Everything new on a page joins the recipient's one open task for that page.

Each recipient keeps one task per page: a comment, reply, suggestion, re-opened
comment or direct edit, from the person or from any agent, joins the open task
already linked to the page in the recipient's plan, whatever state it is in
(unstarted, worked, waiting, awaiting review or parked in Later). Only a page
with no open task for the recipient opens one. A review that escalated to a task
is that page's task too, so its link counts as well.

Joining changes only what the task holds. Its holds, armed watches and
dependencies stay as they were. A task parked in Later comes back into the list,
through the node's one amend path, since the person is now waiting on it. A
person's comments that join a task its owner is working on now also reach that
owner at once: the caller wakes it with them (``plans.person_input.joined_reply``);
working on it now is the same test that picks which tasks that wake reaches
(``plans.person_input.running``). The joined task's title is recounted over
every item it now holds.

A task can therefore hold several batches. Each batch's ``delivered_node_id``
is the one record of the task that holds it: settlement reads it to settle a
task only once every batch in it is settled, and a batch already delivered
resolves to that task instead of joining twice.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from infra.write_effects import after_commit
from plans import mutations, notifications, service
from plans.feedback_items import artifact_name, artifact_row, batch_value, load_feedback_items
from plans.node_states import _TERMINAL_STATES, unarchived_sql
from plans.plan_write import transaction
from plans.review_request_framing import REVIEW_PROVENANCE, without_settling

# The provenance a feedback task and its document link carry.
PROVENANCE = "document.feedback_batch"

# An agent's own finish of a page task while it still owes something there.
UNANSWERED_FINISH = (
    "This task can't be marked done or sent for review yet. It still holds:\n{items}\n{next} Then try again."
)
ANSWER_EACH = (
    "Settle each comment: acknowledge it if it needs no answer, accept or reject its suggestion, or resolve it. "
    "Reply only when the reply tells them something they need (a question or a reason counts)."
)
EDIT_FIRST = "Each edit not checked yet says what has to happen first."
# What frees an edit not given to main, by where it is now; each line follows "- an edit on {doc}, not checked yet: ".
EDIT_SIDE_RUN_CHECKING = "a side run of yours has the page and is checking it"
EDIT_AFTER_SIDE_RUN = "it waits until the side run of yours that has the page ends"
EDIT_AFTER_LIMIT = ("a side run of yours stopped at a usage limit; set this task aside and start it again, "
                    "or switch tasks, and you're given it then")
EDIT_IN_MESSAGE = "it's in a message for your next turn, and you're given it when that turn takes the message"
EDIT_AT_START = "you're given it when you next start this task"

# The page task: the recipient's oldest open task linked to the page as its input,
# by a feedback delivery or a review that escalated to a task.
_PAGE_TASK = f"""
    SELECT l.node_id, l.provenance FROM plan_node_artifact_links l
      JOIN plan_nodes n ON n.id=l.node_id
      JOIN plans p ON p.id=n.plan_id
     WHERE l.artifact_id=? AND l.role='input' AND l.provenance IN (?,?)
       AND p.owner_kind='thread' AND p.owner_id=? AND {unarchived_sql('n')}
       AND n.state NOT IN ({",".join("?" for _ in _TERMINAL_STATES)})
     ORDER BY l.created_at,l.node_id LIMIT 1
"""


class Join(NamedTuple):
    """The page's open task a batch joins.

    ``working`` when its owner is on it now and the batch carries the person's comments;
    ``by_review`` when a review request opened it.
    """

    node_id: str
    working: bool
    by_review: bool


def _page_link(db, recipient_thread_id: str, artifact_id: str) -> Any:
    return db.execute(_PAGE_TASK, (
        artifact_id, PROVENANCE, REVIEW_PROVENANCE, recipient_thread_id, *sorted(_TERMINAL_STATES),
    )).fetchone()


def page_task(db, recipient_thread_id: str, artifact_id: str) -> str | None:
    """The recipient's one open task for the page, or None."""
    row = _page_link(db, recipient_thread_id, artifact_id)
    return str(row["node_id"]) if row else None


def _being_worked(db, node_id: str, batch: Any, items: list[dict[str, Any]]) -> bool:
    """The person's comments can reach the owner of this task now: the wake's own test finds it running."""
    from plans import person_input

    if batch_value(batch, "author_kind") != "user" or not any(item["kind"] == "comment" for item in items):
        return False
    return bool(person_input.running(db, [service._node_row(db, node_id)]))


def joining_task(
    db, recipient_thread_id: str, batch: Any, items: list[dict[str, Any]],
) -> Join | None:
    """The page's open task the batch joins, or None when the recipient has none for the page yet."""
    row = _page_link(db, recipient_thread_id, str(batch_value(batch, "artifact_id")))
    if row is None:
        return None
    node_id = str(row["node_id"])
    return Join(node_id, _being_worked(db, node_id, batch, items), row["provenance"] == REVIEW_PROVENANCE)


def delivered_task(db, batch_id: str) -> str | None:
    """The task that already holds a delivered batch, or None."""
    row = db.execute("SELECT delivered_node_id FROM doc_feedback_batches WHERE id=?", (batch_id,)).fetchone()
    return str(row["delivered_node_id"]) if row and row["delivered_node_id"] else None


def earlier(db, node_id: str, batch: Any) -> list[tuple[Any, list[dict[str, Any]]]]:
    """The batches already delivered into the task, oldest first, each with its items, read once."""
    rows = db.execute(
        "SELECT * FROM doc_feedback_batches WHERE delivered_node_id=? AND id<>? ORDER BY created_at,id",
        (node_id, batch_value(batch, "id")),
    ).fetchall()
    return [(row, load_feedback_items(db, row)) for row in rows]


def held_items(delivered: list[tuple[Any, list[dict[str, Any]]]]) -> list[dict[str, Any]]:
    """The items of the batches already delivered into the task, oldest first.

    Delivery clears a batch's edit item, so a batch whose count exceeds its
    comments held one, and it counts as one edit.
    """
    held: list[dict[str, Any]] = []
    for row, items in delivered:
        held += items + ([{"kind": "edit"}] if int(row["item_count"]) > len(items) else [])
    return held


def excerpt(text: str, limit: int = 80) -> str:
    """A comment's body on one line, cut to ``limit`` characters, as the finish refusal quotes it."""
    line = " ".join(str(text or "").split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def refuse_unanswered_finish(db, node_id: str, operation: str) -> None:
    """Refuse an agent's mark_done or request_review on its page task while it owes something there.

    The caller is the agent's main run: a side run's one plan change is adding a follow-up to its
    page's task (``doceditor.side_run_scope``), so it never calls this; its clean end settles the task
    itself when nothing there is owed (``doceditor.page_claims.release_side_run``). Main is one run for
    edits whatever turn it is in. It owes the comment items not yet answered, and edits that
    reached the task but were not given to main; main's clean end checks the edits it was given
    (``doceditor.feedback_answered``). The caller's run is never read from the claim, so an edit
    given to a side run holds the task open until that run's clean release checks it.
    Closing the task without finishing it, and the person's own actions, are not refused.
    """
    if operation not in ("mark_done", "request_review"):
        return
    from doceditor import feedback_answered

    comments, edits = feedback_answered.owed_at_finish(db, node_id, feedback_answered.MAIN)
    if not comments and not edits:
        return
    steps = " ".join(([ANSWER_EACH] if comments else []) + ([EDIT_FIRST] if edits else []))
    raise service.PlanError(UNANSWERED_FINISH.format(
        items=owed_lines(db, comments, edits, freed_by=_freed_by(db, node_id, edits)), next=steps))


def _freed_by(db, node_id: str, edits: list[dict[str, Any]]) -> dict[str, str]:
    """For each edit main may not finish on, what gives it to a run that checks it, by the page's claim now."""
    from doceditor import page_claims

    claim = page_claims.holder(db, node_id)
    reasons: dict[str, str] = {}
    for edit in edits:
        if claim is not None and claim["holder"] == page_claims.FORK:
            mine = edit.get("given_run") is not None and edit["given_run"] == claim["fork_id"]
            reasons[edit["batch_id"]] = EDIT_SIDE_RUN_CHECKING if mine else EDIT_AFTER_SIDE_RUN
        elif claim is not None and claim["holder"] == page_claims.BLOCKED:
            reasons[edit["batch_id"]] = EDIT_AFTER_LIMIT
        elif edit.get("given_message_id"):
            reasons[edit["batch_id"]] = EDIT_IN_MESSAGE
        else:
            reasons[edit["batch_id"]] = EDIT_AT_START
    return reasons


def owed_lines(db, comments: list[dict[str, Any]], edits: list[dict[str, Any]], *,
               freed_by: dict[str, str] | None = None) -> str:
    """What a page task owes, one line per comment, suggestion or edit: the finish refusal's
    list and a side run's open items read the same. ``freed_by`` (the refusal's) ends each edit's
    line with what has to happen before it stops holding the task."""
    names: dict[str, str] = {}

    def name(artifact_id: str) -> str:
        if artifact_id not in names:
            names[artifact_id] = artifact_name(db, artifact_id)
        return names[artifact_id]

    lines = [
        f"- {'suggestion' if c['suggestion'] else 'comment'} {c['comment_id']} on {name(c['artifact_id'])}: "
        f"\"{excerpt(c['body'])}\""
        for c in comments
    ]
    lines += [f"- an edit on {name(e['artifact_id'])}, not checked yet"
              + (f": {freed_by[e['batch_id']]}" if freed_by and e["batch_id"] in freed_by else "") for e in edits]
    return "\n".join(lines)


def _reviews_on(db, node_id: str) -> list[tuple[str, str]]:
    """The (path, requester) each review placed on the task wrote its framing with.

    A review is placed on a task by its request's ``node_id``, whether it opened the task or joined it.
    Each is read the way ``escalate_fork`` names it for ``review_request_framing.description``.
    """
    from doceditor.review_requests import requester_name

    rows = db.execute("SELECT * FROM doc_review_requests WHERE node_id=? ORDER BY created_at,id", (node_id,)).fetchall()
    placed = []
    for row in rows:
        artifact = artifact_row(db, str(row["artifact_id"]))
        if artifact is not None:
            requester = requester_name(db, row) or "the requester"
            placed.append((str(artifact["path"] or artifact["external_id"]), requester))
    return placed


def join(
    db, node_id: str, *, title: str, acceptance: str, blocks: str, intent: str | None, provenance: str,
    settles: bool = True,
) -> None:
    """Add a batch's items to the task through the node's one amend path, bringing it back from Later.

    ``acceptance`` is recounted over everything the task now holds, as its title is.
    ``intent`` restates the task's intent when the person's new comments change
    what it must answer; None leaves it as it is. Unless the task ``settles`` by itself, the framing
    of each review already on it loses its settles-by-itself clause
    (``review_request_framing.without_settling``).
    """
    with transaction(db) as connection:
        node = service._node_row(connection, node_id)
        held = str(node["description"] or "")
        described = (f"{held}\n\n{blocks}".lstrip() if settles
                     else without_settling(held, blocks, _reviews_on(connection, node_id)))
        restated: dict[str, Any] = {} if intent is None else {"intent": intent}
        # A task parked in Later comes back: the person is waiting on it now. The flip's
        # event carries this provenance, which says why.
        back: dict[str, Any] = {"later": False} if node["later"] else {}
        mutations.edit_node(
            node_id, title=title, acceptance_criteria=acceptance, description=described,
            **restated, **back, provenance=provenance, db=connection,
        )
        plan_id = str(node["plan_id"])

        def notify() -> None:
            """Refresh the plan view once the amend commits."""
            notifications.notify_after_commit((plan_id,), db=connection)

        after_commit(connection, notify)
