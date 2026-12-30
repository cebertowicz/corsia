"""The change notice an agent has not had yet: kept back by a stop, or made while its hand-over was on its way.

A notice is refused while the step is held or a plan it needs is paused, and one already
waiting is cancelled at the first claim. Nothing is stored for it: the edit is in the task's
own events and the notice in the reader's input. So the two writes that end a stop ask one
question for each step in a worker's hands, or returned to its owner for a verdict: was the
current revision of what the reader works from edited after it got the step, by someone
else, and never told to it?

``holds.clear_write`` asks for the step whose hold ended, ``lifecycle.transition`` for every
plan it resumed. A hand-over whose message was out of date by the time the worker was
attached asks too, and leaves ``OUTDATED`` on the step: every edit then counts, not only a
later one. ``plan_wake_intent`` composes and sends the notice, as for any edit.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from plans import asked as piece
from plans import plan_wake, service

#: The edit that set a task's current revision. A later title-only edit repeats the revision.
RESTATED_SQL = """SELECT rowid AS at, actor_id FROM plan_node_events
    WHERE node_id=? AND event='node_restated' AND json_extract(payload_json,'$.requirements_revision')=?
    ORDER BY rowid LIMIT 1"""
#: On a step whose worker was sent words the task no longer said when the worker was attached.
OUTDATED = "handed_text_outdated"
OUTDATED_SQL = "SELECT 1 FROM plan_node_events WHERE node_id=? AND event=? AND rowid>? LIMIT 1"
RETURNED_SQL = """SELECT rowid AS at FROM plan_node_events
    WHERE node_id=? AND new_state='review_requested' ORDER BY rowid DESC LIMIT 1"""
#: Every notice of one revision to one reader: the ordinary id, then its numbered repeats.
SENT_SQL = "SELECT delivery_state FROM messages WHERE id=? OR (id>? AND id<?)"
#: Not read, and never will be.
_UNTOLD = frozenset({"cancelled", "failed"})


def hold_ended(db, node_id: str) -> None:
    """Tell the worker on this step, or the owner judging it, what it missed, once no hold is left on it."""
    _tell(db, [service._node_row(db, node_id)])


def handed_outdated(db, node, *, sender: str) -> None:
    """Tell the worker just attached to ``node`` what its message left out, now or when a stop on it ends."""
    service._event(db, str(node["id"]), OUTDATED, actor_id=sender, provenance="plans.hand_over")
    _tell(db, [node])


def plans_resumed(db, plan_ids: Iterable[str]) -> None:
    """Tell each worker that holds a step in these plans, or owns one of them, and each owner judging a return."""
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


@dataclass(frozen=True)
class _Reader:
    """Who has the step now: ``since`` is the event that gave it to them, ``plans`` what must run for a notice."""

    thread: str
    who: dict[str, str]
    since: int
    plans: tuple[str, ...]


def _reader(db, step) -> _Reader | None:
    """The live worker on the step, or once that worker returned it, the owner who judges the work."""
    from plans import delegation

    plan_id = str(step["plan_id"])
    if step["state"] == "review_requested":
        plan = service._plan_row(db, plan_id)
        returned = db.execute(RETURNED_SQL, (step["id"],)).fetchone()
        if plan["owner_kind"] != "thread" or returned is None:
            return None
        owner = str(plan["owner_id"])
        return _Reader(owner, {"holder": owner}, returned["at"], (plan_id,))
    epoch = delegation._valid_structured_epoch(step, db)
    if epoch is None:
        return None
    event, attachment = epoch
    worker = str(step["spawned_thread_id"])
    since = db.execute("SELECT rowid AS at FROM plan_node_events WHERE id=?", (event["id"],)).fetchone()["at"]
    if db.execute(OUTDATED_SQL, (step["id"], OUTDATED, since)).fetchone() is not None:
        since = 0
    return _Reader(
        worker, {"worker": worker, "reader": worker}, since, (plan_id, str(attachment["child_plan_id"])))


def _tell(db, steps) -> None:
    from plans import plan_wake_intent

    reads = piece.Reads(db)
    for step in steps:
        if step["spawned_thread_id"] is None:
            continue
        missed = piece.or_today(str(step["id"]), lambda step=step: list(_missed(db, step, reads)))
        for node, reader, repeat in missed or ():
            plan_wake_intent.tell(db, node, step, reads, thread=reader.thread, who=reader.who, repeat=repeat)


def _missed(db, step, reads: piece.Reads) -> Iterator[tuple[Any, _Reader, int]]:
    """Each edited task this step's reader was not told of, and how many notices of it went unread."""
    from plans import holds

    reader = _reader(db, step)
    if reader is None or holds.active_holds(step["id"], db=db):
        return
    if any(service._plan_row(db, plan_id)["state"] != "active" for plan_id in reader.plans):
        return
    asked = piece.resolve(db, str(step["id"]), reads=reads, **reader.who)
    if asked is None:
        return
    for node_id in dict.fromkeys((asked.node_id, asked.run_source, str(step["id"]))):
        node = None if node_id is None else service._node_row(db, node_id)
        if node is None or node["requirements_revision"] == 1:
            continue
        revision = int(node["requirements_revision"])
        edit = db.execute(RESTATED_SQL, (node_id, revision)).fetchone()
        if edit is None or edit["at"] < reader.since or edit["actor_id"] == reader.thread:
            continue
        first = plan_wake.wake_id(plan_wake.INTENT_REVISED, str(node_id), revision, reader.thread)
        sent = [row["delivery_state"] for row in db.execute(SENT_SQL, (first, f"{first}:", f"{first};"))]
        if _UNTOLD.issuperset(sent):
            yield node, reader, len(sent)
