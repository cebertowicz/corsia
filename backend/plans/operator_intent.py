"""Read the displayed intent for a batch of operator nodes."""
from __future__ import annotations

import json

from plans import intent_creation
from infra.thread_title_constants import DEFAULT_THREAD_TITLE

EMPTY = {
    "intent": None, "intent_is_person_comment": False, "intent_parent_title": None,
    "intent_owner_name": None, "intent_run_title": None,
}


#: ``opened``: each asked node and the task that delegated its plan. ``chain``: the nodes its intent runs through.
_SOURCES_SQL = f"""WITH RECURSIVE
        opened AS (
          SELECT n.id, n.workflow_step, n.parent_id,
                 CASE WHEN p.owner_kind = 'thread'
                   THEN ({intent_creation.delegated_parent_sql('p.owner_id')}) END AS delegated_from
          FROM json_each(?) wanted CROSS JOIN plan_nodes n ON n.id = wanted.value
          JOIN plans p ON p.id = n.plan_id
        ),
        intent_roots(opened_id, source_id) AS (
          SELECT opened.id, COALESCE(run.id, selected.id)
          FROM opened
          JOIN plan_nodes selected ON selected.id = COALESCE(opened.delegated_from, opened.id)
          LEFT JOIN plan_nodes run ON run.id = selected.parent_id AND selected.workflow_step IS NOT NULL
            AND run.kind = 'phase' AND run.workflow_ref IS NOT NULL
        ),
        {intent_creation.CANONICAL_CHAIN_SQL}"""


def owners(node_ids: list[str], *, db) -> dict[str, set[tuple[str, str]]]:
    """Each node's ``(owner_kind, owner_id)`` of every plan its intent, or its delegating task, belongs to."""
    if not node_ids:
        return {}
    found: dict[str, set[tuple[str, str]]] = {}
    for row in db.execute(
        f"""{_SOURCES_SQL},
        {intent_creation.SHOWN_SOURCE_SQL},
        named(opened_id, node_id) AS (
          SELECT opened_id, source_id FROM chain
          UNION SELECT opened_id, source_id FROM phase_chain  -- the goal above a run that holds none
          UNION SELECT id, delegated_from FROM opened WHERE delegated_from IS NOT NULL
        )
        SELECT named.opened_id, p.owner_kind, p.owner_id FROM named
          CROSS JOIN plan_nodes n ON n.id = named.node_id JOIN plans p ON p.id = n.plan_id""",
        (json.dumps(node_ids),),
    ).fetchall():
        found.setdefault(str(row["opened_id"]), set()).add((row["owner_kind"], str(row["owner_id"])))
    return found


def _rows(node_ids: list[str], *, db, past_run: bool) -> list:
    """Each node's goal and the names beside it, with the plans the goal and the delegating task sit on."""
    return db.execute(
        f"""{_SOURCES_SQL},
        {intent_creation.SHOWN_SOURCE_SQL}
        SELECT opened.id, source.intent, source.plan_id AS goal_plan_id,
               parent.title AS parent_title, parent.plan_id AS parent_plan_id,
               CASE WHEN parent.id IS NULL THEN NULL ELSE COALESCE(owner.title, ?) END AS owner_name,
               CASE WHEN parent.id IS NULL AND opened.workflow_step IS NOT NULL
                    THEN run.title ELSE NULL END AS run_title
        FROM opened
        JOIN {'shown' if past_run else 'held'} goal ON goal.opened_id = opened.id
        JOIN plan_nodes source ON source.id = goal.source_id
        LEFT JOIN plan_nodes parent ON parent.id = opened.delegated_from
        LEFT JOIN plans source_plan ON source_plan.id = source.plan_id
        LEFT JOIN threads owner ON source_plan.owner_kind = 'thread' AND owner.id = source_plan.owner_id
        LEFT JOIN plan_nodes run ON run.id = opened.parent_id AND run.kind = 'phase' AND run.workflow_ref IS NOT NULL
        """, (json.dumps(node_ids), DEFAULT_THREAD_TITLE),
    ).fetchall()


def _shown(row) -> dict:
    intent = row["intent"]
    return {
        "intent": intent,
        "intent_is_person_comment": bool(intent and intent.startswith("User document feedback:")),
        "intent_parent_title": row["parent_title"],
        "intent_owner_name": row["owner_name"],
        "intent_run_title": row["run_title"],
    }


def read_one(node_id: str, *, reader: str | None, db, past_run: bool) -> dict:
    """``read`` for one node, as the agent ``reader`` may read it; None is a person, who is shown it all.

    The goal and its owner's name are judged by the plan the goal sits on, the delegating
    task's title by that task's plan. The run's title is always on the node's own plan.
    """
    from plans.withheld_projection import for_plan

    row, = _rows([node_id], db=db, past_run=past_run)
    shown = _shown(row)
    if reader is None:
        return shown
    for keys, plan_id in ((("intent", "intent_owner_name"), row["goal_plan_id"]),
                          (("intent_parent_title",), row["parent_plan_id"])):
        if plan_id is not None:
            shown.update(for_plan({key: shown[key] for key in keys}, recipient=reader, plan_id=plan_id, db=db))
    return shown


def read(node_ids: list[str], *, db, past_run: bool = True) -> dict[str, dict]:
    """Resolve worker parents and canonical intent references in one database read.

    ``past_run`` False stops at a workflow run that holds no goal, for a reader not shown the one above it.
    """
    if not node_ids:
        return {}
    result = {str(row["id"]): _shown(row) for row in _rows(node_ids, db=db, past_run=past_run)}
    if len(result) != len(set(node_ids)):
        raise ValueError("Cannot resolve an operator node's canonical intent")
    return result
