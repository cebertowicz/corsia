"""One task or decision as Activity names it, for the person's comments on it.

A key is what Activity's list returns: ``task:<node id>`` or ``decision:<id>``. Both reads
answer nothing for an item the person was never shown. Neither checks who is asking: a
caller matches the item's thread to one the person owns.
"""

from __future__ import annotations

from dataclasses import dataclass

from plans import attention_detail, decision_projection, errors, node_states
from plans.decision_waits import DECISION_RAISED

_DONE = "done"
_CLOSED = "closed"
_TASK_ENDINGS = {**dict.fromkeys(node_states._ACCEPTED_STATES, _DONE), node_states.CLOSED: _CLOSED, "failed": "failed"}
_DECISION_ENDINGS = {"answered": "answered", "invalidated": "withdrawn"}
#: A decision's fields as its open row carries them, less the revision an answer needs.
_DECISION_FIELDS = tuple(field for field in decision_projection.WIRE_FIELDS if field != "revision")


@dataclass(frozen=True, slots=True)
class CommentedItem:
    """What a comment stores about its item: its title, and whether it waited for the person."""

    title: str
    waiting: bool


def _task(db, node_id: str):
    """The person's own task in a thread's plan, whatever its state. A decision's review step is not one."""
    return db.execute(
        f"""SELECT n.id, n.plan_id, n.title, n.description, n.state, n.created_at, n.archived_at,
                   p.owner_id AS thread_id,
                   (p.state <> 'archived' AND {node_states.in_work_sql('n')}
                    AND {node_states.outside_retired_branch_sql('n')}) AS in_work
              FROM plan_nodes n JOIN plans p ON p.id=n.plan_id
             WHERE n.id=? AND n.kind='task' AND n.assignee='user' AND p.owner_kind='thread'
               AND NOT EXISTS (SELECT 1 FROM plan_node_artifact_links l
                                 JOIN artifact_identities i ON i.id=l.artifact_id
                                WHERE l.node_id=n.id AND l.role='attention' AND i.type=?)""",
        (node_id, decision_projection.DECISION_TYPE),
    ).fetchone()


def _task_waits(row) -> bool:
    return bool(row["in_work"]) and row["state"] in ("pending", "active")


def _decision(db, decision_id: str) -> dict | None:
    """The decision, if it was ever raised to the person.

    Its state can't say: rewording a raised one makes it a draft again, and one withdrawn
    before it was raised looks like one withdrawn after.
    """
    try:
        decision = decision_projection.read(decision_id, db=db)
    except errors.PlanError:
        return None
    raised = db.execute(
        "SELECT 1 FROM plan_node_events WHERE node_id=? AND event=? LIMIT 1", (decision["node_id"], DECISION_RAISED),
    ).fetchone()
    return decision if raised else None


def _decision_waits(db, decision: dict) -> bool:
    """Whether they can still answer it: raised, and its plan and the work it is for not ended."""
    artifact_id = decision["artifact_id"]
    return (decision["state"] == decision["attention_state"] == decision_projection.RAISED
            and decision_projection.answerable(db, {artifact_id: decision["source_node_id"]})[artifact_id])


def commented_item(key: str, thread_id: str, *, db) -> CommentedItem | None:
    """The item's title and whether it waits for the person, if this thread is its source."""
    kind, _, item_id = key.partition(":")
    if kind == "task" and (row := _task(db, item_id)) is not None and row["thread_id"] == thread_id:
        return CommentedItem(str(row["title"]), _task_waits(row))
    if kind == "decision" and (found := _decision(db, item_id)) is not None and found["thread_id"] == thread_id:
        return CommentedItem(str(found["title"]), _decision_waits(db, found))
    return None


def read_item(key: str, *, db) -> dict | None:
    """The item in the shape of its Activity row, open or closed, with nothing to act on it with.

    ``closed_as`` says how it closed, or None. An archived task is gone, as it is from its plan.
    """
    kind, _, item_id = key.partition(":")
    if kind == "task" and (row := _task(db, item_id)) is not None and row["archived_at"] is None:
        closed_as = _TASK_ENDINGS.get(row["state"]) or (None if row["in_work"] else _CLOSED)
        return _item(db, key, row["thread_id"], row["title"], row["created_at"], closed_as, {
            "plan_id": row["plan_id"], "node_id": row["id"], "description": row["description"],
        })
    if kind == "decision" and (found := _decision(db, item_id)) is not None:
        detail = {field: found[field] for field in (*_DECISION_FIELDS, "answer")}
        return _item(db, key, found["thread_id"], found["title"], found["raised_at"] or found["created_at"],
                     _DECISION_ENDINGS.get(found["state"]), detail)
    return None


def _item(db, key: str, thread_id: str, title: str, raised_at: str, closed_as: str | None, detail: dict) -> dict | None:
    source = attention_detail._sources(db, {thread_id}).get(thread_id)
    if source is None:
        return None
    kind, _, item_id = key.partition(":")
    if kind == "decision":
        detail = {**detail, "source": source}
    return {"key": key, "external_id": item_id, "renderer": kind, "kind": kind, "title": title, "source": source,
            "raised_at": raised_at, "open": None, "closed_as": closed_as, "detail": detail}
