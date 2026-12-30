"""The change notice a held step or a paused plan kept from a worker, sent when the work resumes.

A notice is refused while the worker's step is held or a plan it needs is paused, and one
already waiting is cancelled at the first claim. Nothing is stored for it: the edit is in
the task's own events and the notice in the worker's input. So the two writes that end a
stop ask one question for each step a live worker holds: was the current revision of what
it works from edited after it took the step, by someone else, and never told to it?

``holds.clear_write`` asks for the step whose hold ended, ``lifecycle.transition`` for every
plan it resumed. ``plan_wake_intent`` composes and sends the notice, as for any edit.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from plans import asked as piece
from plans import plan_wake, service

#: The edit that set a task's current revision. A later title-only edit repeats the revision.
RESTATED_SQL = """SELECT rowid AS at, actor_id FROM plan_node_events
    WHERE node_id=? AND event='node_restated' AND json_extract(payload_json,'$.requirements_revision')=?
    ORDER BY rowid LIMIT 1"""
#: Every notice of one revision to one worker: the ordinary id, then its numbered repeats.
SENT_SQL = "SELECT delivery_state FROM messages WHERE id=? OR (id>? AND id<?)"
#: Not read by the worker, and never will be.
_UNTOLD = frozenset({"cancelled", "failed"})


def hold_ended(db, node_id: str) -> None:
    """Tell the worker on this step what it missed, once no hold is left on it."""
    _tell(db, [service._node_row(db, node_id)])


def plans_resumed(db, plan_ids: Iterable[str]) -> None:
    """Tell each worker that holds a step in these plans, or owns one of them, what it missed."""
    moved = set(plan_ids)
    for plan_id in sorted(moved):
        steps = piece.or_today(f"(steps of plan {plan_id})", lambda plan_id=plan_id: _steps(db, plan_id, moved))
        _tell(db, steps or ())


def _steps(db, plan_id: str, moved: set[str]) -> list:
    """The steps handed out from one plan, and the one its owner was handed when that step's plan did not move."""
    from plans import delegation, plan_wake_intent

    steps = db.execute(plan_wake_intent.handed_sql(db), (plan_id,)).fetchall()
    plan = service._plan_row(db, plan_id)
    if plan["parent_plan_id"] is not None and plan["parent_plan_id"] not in moved:
        held = delegation.handed_task(str(plan["owner_id"]), db=db)
        steps += [] if held is None else [held]
    return steps


def _tell(db, steps) -> None:
    from plans import plan_wake_intent

    for step in steps:
        if step["spawned_thread_id"] is None or step["state"] == "review_requested":
            continue
        missed = piece.or_today(str(step["id"]), lambda step=step: list(_missed(db, step)))
        for node, repeat in missed or ():
            plan_wake_intent.tell_worker(db, node, step, repeat=repeat)


def _missed(db, step) -> Iterator[tuple[Any, int]]:
    """Each edited task this step's worker was not told of, and how many notices of it went unread."""
    from plans import delegation, holds

    worker = str(step["spawned_thread_id"])
    epoch = delegation._valid_structured_epoch(step, db)
    if epoch is None or holds.active_holds(step["id"], db=db):
        return
    event, attachment = epoch
    needed = (step["plan_id"], attachment["child_plan_id"])
    if any(service._plan_row(db, plan_id)["state"] != "active" for plan_id in needed):
        return
    asked = piece.resolve(db, str(step["id"]), worker=worker, reader=worker)
    if asked is None:
        return
    taken = db.execute("SELECT rowid AS at FROM plan_node_events WHERE id=?", (event["id"],)).fetchone()["at"]
    for node_id in dict.fromkeys((asked.node_id, asked.run_source, str(step["id"]))):
        node = None if node_id is None else service._node_row(db, node_id)
        if node is None or node["requirements_revision"] == 1:
            continue
        revision = int(node["requirements_revision"])
        edit = db.execute(RESTATED_SQL, (node_id, revision)).fetchone()
        if edit is None or edit["at"] < taken or edit["actor_id"] == worker:
            continue
        first = plan_wake.wake_id(plan_wake.INTENT_REVISED, str(node_id), revision, worker)
        sent = [row["delivery_state"] for row in db.execute(SENT_SQL, (first, f"{first}:", f"{first};"))]
        if _UNTOLD.issuperset(sent):
            yield node, len(sent)
