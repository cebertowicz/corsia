"""The plan rollup over the open tree: ``rollup`` for a read that costs open work (#731 S2-1).

``plans.rollup`` projects every unarchived node of a plan. This projects the rows
``plans.open_tree`` loaded (the open work, a recent window of settled leaves and the
ancestors they climb through) into the same ``PlanRollup`` and node dicts, reading
each per-node fact (completion, links, waits, a rejected round's feedback) for those
rows alone. A node carries ``is_parent``, the stored fact ``node_states``
reads to know a parent whose children are not loaded.

The full projection stays the reference for the pane and for the tests that hold the
two equal (``tests/test_plan_open_tree_equivalence.py``).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal, overload

from infra.packed_rows import fetch_all
from plans import (
    artifact_links, hierarchy, node_states, node_waits, open_tree, open_tree_many, projections, rollup, service,
)
from plans.models import PlanState

_ID_CHUNK = 400


def _in_chunks(connection, sql: str, ids: Iterable[str]) -> list:
    """Run ``sql`` (one ``{marks}`` placeholder) over ids in bounded ``IN`` lists."""
    unique = list(dict.fromkeys(ids))
    rows: list = []
    for start in range(0, len(unique), _ID_CHUNK):
        chunk = unique[start:start + _ID_CHUNK]
        rows.extend(fetch_all(connection, sql.format(marks=",".join("?" for _ in chunk)), chunk))
    return rows


def completions(connection, node_ids: Iterable[str]) -> dict:
    """Each node's latest acceptance event (``rollup._settlements``' ``completed``)."""
    rows = _in_chunks(
        connection,
        """SELECT e.id,e.node_id,e.created_at FROM plan_node_events e
           WHERE e.node_id IN ({marks}) AND e.event='state_transition'
             AND e.new_state IN ('accepted','accepted_with_followup')
           ORDER BY e.created_at,e.rowid""",
        node_ids,
    )
    return {row["node_id"]: row for row in sorted(rows, key=lambda row: row["created_at"])}


def sent_back_feedback(connection, node_ids: Iterable[str]) -> dict[str, str]:
    """The feedback each of these sent-back rounds got (``rollup._settlements``' ``sent_back``)."""
    rows = _in_chunks(
        connection,
        f"""SELECT e.node_id,e.created_at,e.payload_json FROM plan_node_events e
            JOIN plan_nodes n ON n.id=e.node_id
            WHERE e.node_id IN ({{marks}}) AND {rollup.round_feedback_sql('n', 'e')}
            ORDER BY e.created_at,e.rowid""",
        node_ids,
    )
    return rollup.round_feedback(sorted(rows, key=lambda row: row["created_at"]))


def links(connection, node_ids: Iterable[str]) -> dict:
    """The artifact links of these nodes (``rollup._links_by_node``)."""
    rows = _in_chunks(
        connection,
        f"""SELECT l.*,{artifact_links.LINK_IDENTITY_COLUMNS}
            FROM plan_node_artifact_links l
            JOIN artifact_identities i ON i.id=l.artifact_id
            WHERE l.node_id IN ({{marks}}) ORDER BY l.role,l.artifact_id""",
        node_ids,
    )
    indexed: dict[str, list[dict]] = {}
    for row in rows:
        indexed.setdefault(row["node_id"], []).append(dict(row))
    return indexed


@dataclass
class GroupFacts:
    """The per-node facts of a whole group of plans, read once for the group.

    Every read here is keyed by node id and says nothing about which plan a node belongs to
    (``completions``, ``links``, ``sent_back_feedback``, ``hierarchy.shown_worker_plans``,
    ``node_waits.project``), so a read of many plans can ask once for all of them instead of
    once per plan. Only ``rollup._dependent_titles`` stays per plan: its rule is that a plan
    discloses no other plan's titles.
    """

    completed: dict[str, Any]
    linked: dict[str, list[dict]]
    waits: dict[str, tuple[list[str], str | None]]
    child_plans: dict[str, Any]
    feedback: dict[str, str]


def read_facts(connection, rows: Iterable[Any]) -> GroupFacts:
    """The group's feedback, worker plans, waits, completions and links, asked once each.

    Pass the rows of more than one plan and every index is a superset of what each plan
    would have read for itself, keyed by the same ids: a caller looks a fact up only for the
    rows it lists, so a wider group changes what is fetched, never what is returned.
    """
    rows = list(rows)
    return GroupFacts(
        feedback=sent_back_feedback(connection, [
            str(row["follow_up_of"]) for row in rows if row["follow_up_of"] is not None
        ]),
        child_plans=hierarchy.shown_worker_plans(connection, rows),
        waits=node_waits.project(connection, rows),
        completed=completions(connection, [str(row["id"]) for row in rows]),
        linked=links(connection, [str(row["id"]) for row in rows]),
    )


def _prime_leaf_worker_states(connection, child_plans, memo, parent_id):
    """Read sibling workers without delegated leaves together in this projection."""
    from plans import admission, aggregates

    ids = list(dict.fromkeys(
        str(plan["id"]) for plan in child_plans.values()
        if str(plan["id"]) != parent_id and str(plan["id"]) not in memo
    ))
    if len(ids) < 2 or not aggregates.ready(connection):
        return
    for start in range(0, len(ids), _ID_CHUNK):
        trees = open_tree_many.load_many(connection, ids[start:start + _ID_CHUNK])
        eligible = {}
        pairs = []
        for plan_id, tree in trees.items():
            leaves = [row for row in open_tree.leaves(tree) if row["state"] not in service._TERMINAL_STATES]
            if any(row["spawned_thread_id"] is not None for row in leaves):
                continue
            eligible[plan_id] = tree
            pairs.extend((row, tree.plan) for row in leaves)
        if not eligible:
            continue
        projected = admission.project_many(pairs, db=connection, memo=memo)
        for plan_id, tree in eligible.items():
            projections._plan_state(
                connection, plan_id, memo, plan=tree.plan, tree=tree,
                projected=projected, aggregates_ready=True,
            )


def rollup_open(
    connection, tree: open_tree.OpenTree, memo: dict[str, PlanState], *,
    child_depth: int | None = 0, window: open_tree.FoldWindow | None = None,
    facts: GroupFacts | None = None, include_progress: bool = True,
) -> rollup.PlanProjection:
    """Project the loaded rows as ``rollup.rollup_thread`` does the whole plan.

    Children are summaries at ``child_depth`` 0; deeper, each shown worker plan is read as
    an open tree of its own (with ``window``) and projected one level less deep.
    ``facts`` is a group's already-read facts; without one this plan reads its own.
    """
    plan = tree.plan
    # A sent-back round is history of its task and never a row; nothing beneath it is one either.
    rounds = {str(row["id"]) for row in tree.rows if row["sent_back"]}
    listed = [
        (row, path) for row, path in tree.listed
        if str(row["id"]) not in rounds and rounds.isdisjoint(path)
    ]
    rows = [row for row, _path in listed]
    facts = facts or read_facts(connection, tree.rows)
    feedback = facts.feedback
    child_plans = facts.child_plans
    _prime_leaf_worker_states(
        connection, {str(row["id"]): child_plans[str(row["id"])] for row in rows
                     if str(row["id"]) in child_plans}, memo, str(plan["id"]),
    )
    waits = facts.waits
    titles = rollup._dependent_titles(connection, str(plan["id"]), rows)
    completed, linked = facts.completed, facts.linked
    ordered: list[dict] = []
    for row, path in listed:
        node = rollup._node_rollup(
            connection, row, path, completed, linked, waits, titles, 0, memo,
            child_plans, {},
        )
        node["is_parent"] = node_states.stored_parent(row)
        if child_depth != 0 and str(row["id"]) in child_plans:
            child = child_plans[str(row["id"])]
            node["child_plan"] = rollup_open(
                connection, open_tree.load(connection, str(child["id"]), fold_window=window), memo,
                child_depth=None if child_depth is None else child_depth - 1, window=window,
            )
        if node["follow_up_of"] in feedback and node["state"] in ("pending", "active"):
            node["sent_back_because"] = feedback[node["follow_up_of"]] or None
        ordered.append(node)
    plan_data = rollup._plan_data(plan)
    if not include_progress:
        return rollup.PlanProjection(plan=plan_data, nodes=ordered, tree=tree)
    state = projections._plan_state(connection, str(plan["id"]), memo, plan=plan, tree=tree)
    return rollup.PlanRollup(
        plan=plan_data, progress=asdict(state.progress), nodes=ordered,
        moving=state.moving, open_above=state.open_above, tree=tree,
    )


@overload
def rollup_plans(
    connection, plan_rows, memo: dict[str, PlanState], *, child_depth: int | None = 0,
    window: open_tree.FoldWindow | None = None, include_progress: Literal[True] = True,
) -> list[rollup.PlanRollup]: ...


@overload
def rollup_plans(
    connection, plan_rows, memo: dict[str, PlanState], *, child_depth: int | None = 0,
    window: open_tree.FoldWindow | None = None, include_progress: Literal[False],
) -> list[rollup.PlanProjection]: ...


def rollup_plans(
    connection, plan_rows, memo: dict[str, PlanState], *, child_depth: int | None = 0,
    window: open_tree.FoldWindow | None = None, include_progress: bool = True,
) -> Sequence[rollup.PlanProjection]:
    """Project sibling plans over their open trees, each with the folded rows ``window`` lists.

    A read that lists no folded rows (``cap`` 0, the chat list) loads every plan's open
    rows in one statement per chunk of plans: the window it asks for is empty by
    definition, so the per-plan loads cost only their own round trips.

    ``include_progress=False`` omits top-level progress and liveness for callers
    that do not consume them. Child summaries still include their own progress.
    """
    if window is None or window.cap == 0:
        trees = open_tree_many.load_many(connection, [str(plan["id"]) for plan in plan_rows])
        # One read of every per-node fact for the whole group, so a chat-list read of 80
        # plans asks for these five facts five times instead of 400 times.
        facts = read_facts(connection, [row for tree in trees.values() for row in tree.rows])
        return [
            rollup_open(
                connection, trees[str(plan["id"])], memo, child_depth=child_depth,
                window=window, facts=facts, include_progress=include_progress,
            )
            for plan in plan_rows
        ]
    return [
        rollup_open(
            connection, open_tree.load(connection, str(plan["id"]), fold_window=window), memo,
            child_depth=child_depth, window=window, include_progress=include_progress,
        )
        for plan in plan_rows
    ]


def rollup_thread(
    plan_id: str, *, db, memo: dict[str, PlanState] | None = None,
    window: open_tree.FoldWindow | None = None,
) -> rollup.PlanRollup:
    """``rollup.rollup_thread`` over the open work, summary-depth children."""
    with service._connection(db) as connection:
        return rollup_plans(
            connection, [service._plan_row(connection, plan_id)], {} if memo is None else memo,
            window=window,
        )[0]


def rollup_scope(
    owner_kind: str, owner_id: str, *, db, memo: dict[str, PlanState] | None = None,
    window: open_tree.FoldWindow | None = None,
) -> rollup.ScopeRollup:
    """``rollup.rollup_scope`` over the open work of each plan, summary-depth children."""
    if owner_kind not in {"workspace_scope", "project_scope"}:
        raise service.PlanError("scope rollup requires workspace or project identity")
    hierarchy.validate_owner(owner_kind, owner_id, db=db)
    root = db.execute(
        "SELECT * FROM plans WHERE owner_kind=? AND owner_id=?", (owner_kind, owner_id),
    ).fetchone()
    memo = {} if memo is None else memo
    plans = []
    for row in hierarchy.descendants(db, [] if root is None else [root["id"]]):
        if row["shown_under_step"]:
            continue
        projected = rollup_plans(db, [row], memo, window=window)[0]
        if _visible(projected):
            plans.append(projected)
    return rollup.ScopeRollup(scope={"kind": owner_kind, "id": owner_id}, plans=plans)


def _visible(projected: rollup.PlanRollup) -> bool:
    if projected.plan["state"] == "archived":
        return False
    return bool(projected.nodes) or projected.tree.plan["top_roots"] > 0 or projected.progress["liveness"] != "idle"


def child_plan_for_spawnable(
    node_id: str, *, db, child_depth: int = 1, memo: dict[str, PlanState] | None = None,
    window: open_tree.FoldWindow | None = None,
) -> rollup.PlanRollup | None:
    """The plan attached to one node, listed over its open work with bounded child detail."""
    node = service._node_row(db, node_id)
    child = hierarchy.shown_worker_plans(db, [node]).get(str(node["id"]))
    if child is None:
        return None
    return rollup_plans(db, [child], {} if memo is None else memo, child_depth=child_depth - 1, window=window)[0]

