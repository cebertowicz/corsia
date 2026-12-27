"""One task or decision as Activity names it, for the person's comments on it.

A key is what Activity's list returns: ``task:<node id>`` or ``decision:<id>``. Every read
answers nothing for an item the person was never shown. None checks who is asking: a
caller matches the item's thread to one the person owns.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass

from plans import attention_detail, decision_projection, node_states
from plans.decision_waits import DECISION_RAISED

#: A decision's fields as its open row carries them, less the revision an answer needs.
_DECISION_FIELDS = tuple(field for field in decision_projection.WIRE_FIELDS if field != "revision")


@dataclass(frozen=True, slots=True)
class CommentedItem:
    """What a comment stores about its item: its title, and whether it waited for the person."""

    title: str
    waiting: bool


def _tasks(db, node_ids: list[str]) -> dict:
    """The person's own tasks among these, in threads' plans, whatever their state. A decision's review step is not one."""
    rows = db.execute(
        f"""SELECT n.id, n.plan_id, n.title, n.description, n.state, n.created_at, n.archived_at,
                   p.owner_id AS thread_id,
                   (p.state <> 'archived' AND {node_states.in_work_sql('n')}
                    AND {node_states.outside_retired_branch_sql('n')}) AS in_work
              FROM json_each(?) wanted CROSS JOIN plan_nodes n ON n.id=wanted.value JOIN plans p ON p.id=n.plan_id
             WHERE n.kind='task' AND n.assignee='user' AND p.owner_kind='thread'
               AND NOT EXISTS (SELECT 1 FROM plan_node_artifact_links l
                                 JOIN artifact_identities i ON i.id=l.artifact_id
                                WHERE l.node_id=n.id AND l.role='attention' AND i.type=?)""",
        (json.dumps(node_ids), decision_projection.DECISION_TYPE),
    ).fetchall() if node_ids else []
    return {row["id"]: row for row in rows}


def _task_waits(row) -> bool:
    return bool(row["in_work"]) and row["state"] in ("pending", "active")


def _decisions(db, decision_ids: list[str]) -> dict[str, dict]:
    """The decisions among these that were ever raised to the person.

    A decision's state can't say: rewording a raised one makes it a draft again, and one withdrawn
    before it was raised looks like one withdrawn after.
    """
    found = decision_projection.read_many(decision_ids, db=db) if decision_ids else {}
    raised = {row[0] for row in db.execute(
        "SELECT wanted.value FROM json_each(?) wanted WHERE EXISTS "
        "(SELECT 1 FROM plan_node_events e WHERE e.node_id=wanted.value AND e.event=?)",
        (json.dumps(sorted({decision["node_id"] for decision in found.values()})), DECISION_RAISED),
    )} if found else set()
    return {decision_id: decision for decision_id, decision in found.items() if decision["node_id"] in raised}


def _decision_waits(db, decision: dict) -> bool:
    """Whether they can still answer it: raised, and its plan and the work it is for not ended."""
    artifact_id = decision["artifact_id"]
    return (decision["state"] == decision["attention_state"] == decision_projection.RAISED
            and decision_projection.answerable(db, {artifact_id: decision["source_node_id"]})[artifact_id])


def commented_item(key: str, thread_id: str, *, db) -> CommentedItem | None:
    """The item's title and whether it waits for the person, if this thread is its source."""
    kind, _, item_id = key.partition(":")
    if kind == "task" and (row := _tasks(db, [item_id]).get(item_id)) is not None and row["thread_id"] == thread_id:
        return CommentedItem(str(row["title"]), _task_waits(row))
    if kind == "decision" and (found := _decisions(db, [item_id]).get(item_id)) and found["thread_id"] == thread_id:
        return CommentedItem(str(found["title"]), _decision_waits(db, found))
    return None


def read_item(key: str, *, db) -> dict | None:
    """One item, as ``read_items`` gives it."""
    return read_items([key], db=db).get(key)


def read_items(keys: Iterable[str], *, db) -> dict[str, dict]:
    """Items in the shape of their Activity rows, open or closed, with nothing to act on them with.

    A fixed number of reads however many are asked for. One there is nothing to show for is left out,
    and an archived task is one: it is gone, as it is from its plan.
    """
    named = [(key, *key.partition(":")[::2]) for key in dict.fromkeys(keys)]
    tasks = _tasks(db, [item_id for _, kind, item_id in named if kind == "task"])
    decisions = _decisions(db, [item_id for _, kind, item_id in named if kind == "decision"])
    sources = attention_detail._sources(db, {found["thread_id"] for found in (*tasks.values(), *decisions.values())})
    items = {}
    for key, kind, item_id in named:
        if kind == "task" and (row := tasks.get(item_id)) is not None and row["archived_at"] is None:
            thread_id, title, raised_at = row["thread_id"], row["title"], row["created_at"]
            detail = {"plan_id": row["plan_id"], "node_id": row["id"], "description": row["description"]}
        elif kind == "decision" and (found := decisions.get(item_id)) is not None:
            thread_id, title, raised_at = found["thread_id"], found["title"], found["raised_at"] or found["created_at"]
            detail = {field: found[field] for field in (*_DECISION_FIELDS, "answer")} | {"source": sources.get(thread_id)}
        else:
            continue
        if (source := sources.get(thread_id)) is not None:
            items[key] = {"key": key, "external_id": item_id, "renderer": kind, "kind": kind, "title": title,
                          "source": source, "raised_at": raised_at, "open": None, "detail": detail}
    return items
