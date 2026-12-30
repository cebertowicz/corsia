"""What a handoff says about the task itself, beside its ``next`` block.

The ``next`` block names the task a thread now holds and spends its bytes on
what every handoff needs. A task somebody else wrote needs more: its executor
did not write it, so a task whose whole content is its description (a
document-feedback task's items) would otherwise arrive as a title and a read
still to make.

Both ways a task reaches its executor, the work-selected wake and the result
of the close that selects it, ask this module the same questions, so they
cannot answer them differently: whether the task's description and step hint are
carried, and how a carried description is bounded. A description is whole up
to a ceiling and past it names the read that returns the rest. One writer makes
that cut wherever the handoff is composed.

Every handoff of such a task carries its description, a task set aside and
taken back included. Nothing records what was carried, so nothing can claim
the executor saw a text it never read; the cost is the description again each
time the task returns.

What was asked comes back the same way (``plans.asked``). A task that is the whole
piece of work shows its goal in its own row of the block, beside the criteria
already there; a part of one brings the piece's goal and done-when list beside the
block. A goal the row has no room for goes beside it too, never trimmed.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from plans import asked as piece
from plans.close_next_bounds import ASKED_MAX_BYTES, NEXT_BLOCK_MAX_BYTES, json_bytes

#: The fact beside ``next`` that carries the selected task's description.
RESULT_KEY = "selected_description"


def bounded_field(db, node, own_plan_id: str):
    """Return the writer of one handoff field about ``node``.

    ``own_plan_id`` is the plan of the thread the handoff goes to: a task held
    in another thread's plan names that thread in its cut, so the cut names a
    read its holder can make.
    """
    from plans import service
    from plans.close_next_bounds import json_bytes
    from prompts import plan_tools as text

    node_id = str(node["id"])
    held = service._plan_row(db, node["plan_id"])
    foreign = str(held["id"]) != own_plan_id and held["owner_kind"] == "thread"
    return functools.partial(
        text.revision_field, measure=json_bytes, node_id=node_id,
        plan_thread=str(held["owner_id"]) if foreign else None,
    )


def written_by_another(db, node_id: str, executor: str) -> bool:
    """Whether someone other than its executor created this task.

    An executor wrote its own tasks and needs no copy of them. The author is
    the actor of the task's ``node_created`` event, and an event that records
    no actor is another author: a trusted writer's, as a document-feedback or
    lesson-review task is created. Only a task with no creation event has no
    known author, and that is not evidence of another one.
    """
    created = db.execute(
        "SELECT actor_id FROM plan_node_events WHERE node_id=? AND event='node_created' "
        "ORDER BY created_at,id LIMIT 1",
        (node_id,),
    ).fetchone()
    return created is not None and created["actor_id"] != executor


def owed(db, node, executor: str) -> bool:
    """Whether a handoff of this task owes its executor the description.

    Owed when the task has a description and someone else created it, on
    every handoff: one definition for both routes.
    """
    description = node["description"]
    return bool(description) and written_by_another(db, str(node["id"]), executor)


def step_hint(db, node) -> dict:
    """The just-selected agent step's delegation and sub-task affordances."""
    if node["kind"] != "task" or node["workflow_step"] is None:
        return {}
    from plans.workflow_fields import creation_payload

    if creation_payload(db, node["id"]).get("workflow_by") in ("person", "reviewer"):
        return {}
    node_id = str(node["id"])
    return {"step_hint": (
        f"You can hand this step to a worker (delegate_task with plan_node_id {node_id}) "
        f"and add its smaller tasks under it (add with parent_id {node_id})."
    )}


def _piece_above(db, node_id: str, holder: str) -> dict:
    """What was asked, for a part of a piece of work ``holder`` has in hand; empty for a whole piece, which shows its own."""
    about = piece.beside(db, node_id, holder=holder, max_bytes=ASKED_MAX_BYTES, in_hand=True)
    return about if about and about["asked"]["node_id"] != node_id else {}


def read(db, node_id: str, reader: str | None) -> dict:
    """What a read of one task adds when its reader has that task in hand, or was handed it; empty for any other.

    A part's own row says what the part does. An agent that checks it for the conditions
    on its work would otherwise take that row for all of them.
    """
    from plans import admission_attempts, delegation

    if reader is None:
        return {}
    attempt = admission_attempts.open_attempt(db, node_id)
    if attempt is None or attempt["executor_thread_id"] != reader:
        handed = delegation.handed_task(reader, db=db)
        if handed is None or handed["id"] != node_id:
            return {}
    return _piece_above(db, node_id, reader)


def started(db, node, reply: dict, *, was_selected: bool, acting: str | None) -> dict:
    """What a reply adds when its call newly selected the task; empty when it did not, or the task was selected already.

    What was asked comes with a part of a piece of work, to the executor alone: the
    reply already shows a whole piece's own goal and criteria.
    """
    selection = reply["admission"].get("selection")
    if was_selected or selection is None:
        return {}
    facts = step_hint(db, node)
    if acting == selection["executor_thread_id"]:
        facts.update(_piece_above(db, str(node["id"]), selection["executor_thread_id"]))
    return facts


def answered(db, node_id: str | None, acting: str, send: Callable[[], Any]) -> Any:
    """The reply to an agent's own call, with what a start adds when the call put its task back in its slot.

    An agent is sent no notice of its own write, so a call that ends the last stop on its
    task is the one place it can read what was asked, and any edit made meanwhile.
    """
    from plans import admission_attempts, service

    was_selected = node_id is not None and admission_attempts.open_attempt(db, node_id) is not None
    reply = send()
    if not isinstance(reply, dict) or "admission" not in reply or (reply.get("node") or {}).get("id") != node_id:
        return reply
    selection = reply["admission"].get("selection")
    if selection is not None and selection["executor_thread_id"] == acting:
        node = service._node_row(db, node_id)
        reply.update(started(db, node, reply, was_selected=was_selected, acting=acting))
    return reply


def goal(db, block: dict, executor: str, *, told: bool = False) -> dict:
    """Bring the goal of the task ``block`` just handed ``executor``: in its row, or as the fact returned.

    Only where the row carries criteria. ``told`` when the message already carries what
    was asked about its own subject, which a second copy beside it would confuse.
    """
    selected = block["selected"]
    if selected is None or "acceptance_criteria" not in selected:
        return {}
    node_id = selected["id"]

    def compose() -> dict | None:
        asked = piece.resolve(db, node_id, holder=executor)
        if asked is None:
            return None
        if asked.node_id == node_id:
            if asked.intent == asked.title:  # no goal of its own, and the row has the title
                return None
            if json_bytes({**block, "selected": {**selected, "intent": asked.intent}}) <= NEXT_BLOCK_MAX_BYTES:
                selected["intent"] = asked.intent
                return None
        if told:
            return None
        return {"asked": piece.block(asked, reader_thread=executor, max_bytes=ASKED_MAX_BYTES, in_hand=True)}

    return piece.or_today(node_id, compose) or {}


def fact(db, node_id: str, executor: str) -> dict:
    """Return the description and step hint owed on a handoff.

    Either fact may be absent; an eligible agent step carries its hint even
    without a description. ``cut`` is the
    writer's own answer to whether the text was cut at its ceiling: a field
    that differs from the stored description is a cut one. Resolves the
    executor's own thread plan through ``service.ensure_plan``, which creates
    that plan when it does not exist.
    """
    from plans import service
    from plans.close_next_bounds import REVISION_BRIEF_MAX_BYTES as cap

    node = service._node_row(db, node_id)
    result = step_hint(db, node)
    if owed(db, node, executor):
        description = str(node["description"])
        own_plan = service.ensure_plan("thread", executor, db=db)
        text = bounded_field(db, node, own_plan.id)(description, cap, what="description")
        result[RESULT_KEY] = {"node_id": node_id, "text": text, "cut": text != description}
    return result


def measured(result: dict) -> dict:
    """Return what a closing result's description cost, from the fact it carries.

    Read from the fact the writer built, never from storage: whether one was
    carried, its serialized bytes, and the writer's cut flag. Nothing of the
    text leaves here.
    """
    from plans.close_next_bounds import json_bytes

    carried = result.get(RESULT_KEY)
    if carried is None:
        return {"description_carried": False, "description_bytes": 0, "description_cut": False}
    return {
        "description_carried": True,
        "description_bytes": json_bytes(carried["text"]),
        "description_cut": carried["cut"],
    }
