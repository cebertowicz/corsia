"""The notice that a task's goal or done-when list changed, to everyone working under it.

An edit of one node tells, once each and never the thread that made it:

- the worker the node was handed to, and whoever runs open work that takes its goal
  from the node;
- every live worker on an open step whose piece of work or run goal is the node, through
  each worker's own plan, however many times the work was handed on;
- the owner of the node's plan, when someone else edited it and the owner holds an open
  step under it, or is judging the node's own return.

``plans.asked`` decides what a step belongs to and whether its reader may be told. The
notice carries the edited node and never another one, so the edit is never hidden behind
the goal of the whole. A reader the resolver leaves out gets no notice it did not already
get, and the plain text where it did. So does one whose lookup failed.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import json
from typing import Any

from plans import aggregates, node_states, service
from plans import asked as piece


@dataclass(frozen=True)
class _Change:
    """The edited node as one reader is told it; ``names`` when it is that reader's piece or run goal."""

    asked: piece.Asked
    names: bool


@dataclass(frozen=True)
class _Reader:
    """What one thread is told; ``step`` is the delegated step, held or awaiting its verdict, that keeps it current."""

    change: _Change | None
    step: Any = None


def notify(db, node_id: str, *, causing_executor: str | None) -> None:
    """Append one current-revision wake to every eligible recipient, once."""
    node = service._node_row(db, node_id)
    for thread, reader in _readers(db, node, causing_executor, piece.Reads(db)).items():
        _send(db, node, thread, reader)


def tell(
    db, node, step, reads: piece.Reads, *, thread: str, who: dict[str, str], repeat: int, with_message: bool = False,
) -> None:
    """Send whoever has ``step`` the notice of ``node``'s edit; ``repeat`` counts the earlier ones."""
    change = _change(db, node, step, reads, **who)
    if change is not None:
        _send(db, node, thread, _Reader(change, step), repeat=repeat, with_message=with_message)


def _send(db, node, thread: str, reader: _Reader, *, repeat: int = 0, with_message: bool = False) -> None:
    from plans import plan_wake

    step = reader.step
    plan_wake.append(
        db,
        recipient=thread,
        kind=plan_wake.INTENT_REVISED,
        subject_id=str(node["id"]),
        revision=int(node["requirements_revision"]),
        plan_id=str((node if step is None else step)["plan_id"]),
        about=f"{thread}:{repeat + 1}" if repeat else thread,
        delegated_step_id=None if step is None else str(step["id"]),
        delegated_worker=None if step is None else str(step["spawned_thread_id"]),
        content=_content(db, node, thread, reader.change),
        with_message=with_message,
    )


def _readers(db, node, editor: str | None, reads: piece.Reads) -> dict[str, _Reader]:
    """Everyone this edit tells, by thread."""
    from plans import delegation

    readers: dict[str, _Reader] = {}
    looked = {editor}
    if (
        node["spawned_thread_id"] is not None
        and node["spawned_thread_id"] != editor
        and node["state"] != "review_requested"
        and delegation._valid_structured_epoch(node, db) is not None
    ):
        attached = str(node["spawned_thread_id"])
        looked.add(attached)
        readers[attached] = _Reader(_change(db, node, node, reads, worker=attached, reader=attached), node)
    inheriting = _open_inheriting_nodes(db, node["id"])
    under, handed = piece.or_today(str(node["id"]), lambda: _reached(db, [node, *inheriting])) or ([], [])
    for step in handed:
        worker = str(step["spawned_thread_id"])
        if worker in looked:
            continue
        looked.add(worker)
        change = _change(db, node, step, reads, worker=worker, reader=worker)
        if change is not None and change.names:
            readers[worker] = _Reader(change, step)
    owner = _executor(db, node)
    if owner is not None and owner not in looked:
        held = _owners(db, node, under, owner, reads)
        if held is not None:
            readers[owner] = held
    for row in inheriting:
        thread = _executor(db, row)
        if thread is None or thread == editor or thread in readers:
            continue
        # A worker the walk looked at and left out keeps the plain text here.
        readers[thread] = _Reader(None if thread in looked else _change(db, node, row, reads, holder=thread))
    return readers


def _change(db, node, step, reads: piece.Reads, **who: str) -> _Change | None:
    """``node`` as the reader of ``step`` is told it, or None when it is left out or the lookup fails."""
    def compose() -> _Change | None:
        asked = piece.resolve(db, str(step["id"]), reads=reads, **who)
        if asked is None:
            return None
        if asked.node_id == node["id"]:
            return _Change(asked, True)
        own = piece.alone(db, node, reader=who.get("holder") or who["reader"], reads=reads)
        return _Change(own, node["id"] in (asked.source, asked.run_source))

    return piece.or_today(str(step["id"]), compose)


def _owners(db, node, under, owner: str, reads: piece.Reads) -> _Reader | None:
    """What the plan's owner is told, when it holds an open step this node's goal is for.

    Work handed to a worker is the worker's until it returns, and a step for the person
    is theirs. Returned work comes first, the node itself included: the plan reads it as
    waiting, so only naming it keeps the notice current. Tasks beside each other belong to
    the same piece, so one answers for all.
    """
    def returned(step) -> bool:
        return step["spawned_thread_id"] is not None and step["state"] == "review_requested"

    held = [
        step for step in under
        if step["plan_id"] == node["plan_id"] and step["kind"] == "task" and (step["id"] != node["id"] or returned(step))
        and step["assignee"] != "user" and (step["spawned_thread_id"] is None or returned(step))
    ]
    parents: set[str] = set()
    for step in sorted(held, key=returned, reverse=True):
        itself = step["id"] == node["id"]
        if step["parent_id"] in parents and not itself:
            continue
        parents.add(step["parent_id"])
        change = _change(db, node, step, reads, holder=owner)
        if change is not None and (change.names or itself):
            return _Reader(change, step if returned(step) else None)
    return None


def _open_inheriting_nodes(db, intent_node_id: str):
    return db.execute(
        f"""SELECT n.* FROM plan_nodes n
            WHERE n.intent_node_id=? AND {node_states.open_sql('n')} ORDER BY n.id""",
        (intent_node_id,),
    ).fetchall()


def under_sql(db) -> str:
    """The unsettled rows at or under the given ones in one plan, walked through its open rows only."""
    return f"""WITH RECURSIVE under(id) AS (
            SELECT value FROM json_each(?)
            UNION
            SELECT c.id FROM under u CROSS JOIN plan_nodes c
             WHERE c.plan_id=? AND c.parent_id=u.id AND {aggregates.open_siblings_sql(db, 'c')})
        SELECT n.* FROM under u CROSS JOIN plan_nodes n WHERE n.id=u.id AND {node_states.open_sql('n')}"""


def handed_sql(db) -> str:
    """The unsettled steps of one plan that name a worker."""
    return f"""SELECT n.* FROM plan_nodes n WHERE n.plan_id=? AND {aggregates.open_siblings_sql(db, 'n')}
        AND n.spawned_thread_id IS NOT NULL AND {node_states.open_sql('n')}"""


def _reached(db, roots) -> tuple[list, list]:
    """The open rows at or under ``roots`` in their own plans, and every step a live worker holds from there down."""
    by_plan: dict[str, list[str]] = {}
    for row in roots:
        by_plan.setdefault(str(row["plan_id"]), []).append(str(row["id"]))
    sql = under_sql(db)
    under = [row for plan_id, ids in by_plan.items() for row in db.execute(sql, (json.dumps(ids), plan_id))]
    return under, list(_handed(db, under))


def _handed(db, under) -> Iterator[Any]:
    """The steps live workers hold among ``under``, then in each of those workers' own plans, and so on down.

    A step its worker has returned is not one of them, and the walk still goes on through it.
    """
    from plans import delegation

    waiting = [step for step in under if step["spawned_thread_id"] is not None]
    plans: set[str] = set()
    while waiting:
        step = waiting.pop(0)
        epoch = delegation._valid_structured_epoch(step, db)
        if epoch is None:
            continue
        if step["state"] != "review_requested":
            yield step
        _event, attachment = epoch
        child_plan = str(attachment["child_plan_id"])
        if child_plan not in plans:
            plans.add(child_plan)
            waiting.extend(db.execute(handed_sql(db), (child_plan,)))


def _executor(db, node) -> str | None:
    from plans import admission

    plan = service._plan_row(db, node["plan_id"])
    return admission._projection().executor_of(node, plan)


def _content(db, node, recipient: str, change: _Change | None) -> str:
    from plans import plan_wake
    from plans.close_next_bounds import REVISION_BRIEF_MAX_BYTES as cap, bounded, title as bounded_title
    from prompts import asked as asked_text, plan_wakes as wakes

    own_plan = service.ensure_plan("thread", recipient, db=db)
    revision = int(node["requirements_revision"])
    if change is None:
        title = bounded_title(str(node["title"]))
        fact = {
            "node_id": str(node["id"]),
            "requirements_revision": revision,
            "title": title,
            "intent": bounded(str(node["intent"] or ""), cap),
            "acceptance_criteria": bounded(str(node["acceptance_criteria"]), cap),
        }
        shorter = None
    else:
        title = bounded_title(change.asked.title)
        fact, cut = (
            {**form, "if_revisions_differ": asked_text.IF_REVISIONS_DIFFER}
            for form in piece.forms(change.asked, reader_thread=recipient)
        )
        shorter = {"intent_revision": cut}
    return plan_wake.with_next(
        db,
        own_plan.id,
        recipient,
        wakes.WAKE_INTENT_REVISED.format(title=title, requirements_revision=revision),
        shorter=shorter,
        intent_revision=fact,
    )
