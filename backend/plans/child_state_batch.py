"""Batch the child plan states used by an open rollup."""

from plans import aggregates, node_states, open_tree, projections
from plans.models import PlanState

_PREFETCH_BATCH = 400


def prefetch_plan_states(connection, plans, memo: dict[str, PlanState]) -> None:
    """Fill a request's child-state memo using batched open trees and admission facts."""
    from plans import admission, errors, open_tree_many, service, tree_rows

    by_id = {str(plan["id"]): plan for plan in plans}
    for plan_id in by_id.keys() & memo.keys():
        if memo[plan_id] is projections._WALKING:
            raise errors.PlanError("plan progress hierarchy contains a cycle")
    pending = {plan_id: plan for plan_id, plan in by_id.items() if plan_id not in memo}
    if not pending:
        return
    use_open = aggregates.ready(connection)
    has_later = node_states.later_ready(connection)
    trees = open_tree_many.load_many(connection, pending) if use_open else {}
    nodes = {} if use_open else tree_rows.many(connection, pending)
    pairs = [
        (row, plan)
        for plan_id, plan in pending.items()
        for row in (open_tree.leaves(trees[plan_id]) if use_open else node_states.leaves(nodes[plan_id]))
        if row["state"] not in service._TERMINAL_STATES
    ]
    projected: dict[str, dict] = {}
    for start in range(0, len(pairs), _PREFETCH_BATCH):
        projected.update(admission.project_many(
            pairs[start:start + _PREFETCH_BATCH], db=connection, memo=memo,
        ))
    for plan_id, plan in pending.items():
        projections._plan_state(
            connection, plan_id, memo, plan=plan, tree=trees.get(plan_id),
            nodes=nodes.get(plan_id), projected=projected, use_open=use_open, has_later=has_later,
        )
