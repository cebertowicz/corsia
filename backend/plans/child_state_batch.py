"""Batch the child plan states used by an open rollup."""

from plans import hierarchy, node_states, open_tree, projections
from plans.models import PlanState


def prefetch_plan_states(connection, plans, memo: dict[str, PlanState]) -> None:
    """Fill a request's child-state memo using batched open trees and admission facts."""
    from plans import admission, errors, open_tree_many

    by_id = {str(plan["id"]): plan for plan in plans}
    for plan_id in by_id.keys() & memo.keys():
        if memo[plan_id] is projections._WALKING:
            raise errors.PlanError("plan progress hierarchy contains a cycle")
    pending = {plan_id: plan for plan_id, plan in by_id.items() if plan_id not in memo}
    if not pending:
        return
    has_later = node_states.later_ready(connection)
    trees = open_tree_many.load_many(connection, pending)
    pairs = [
        (row, plan)
        for plan_id, plan in pending.items()
        for row in projections._incomplete_leaves(open_tree.leaves(trees[plan_id]))
    ]
    projected: dict[str, dict] = {}
    for start in range(0, len(pairs), hierarchy._ID_CHUNK):
        projected.update(admission.project_many(
            pairs[start:start + hierarchy._ID_CHUNK], db=connection, memo=memo,
        ))
    for plan_id, plan in pending.items():
        projections._plan_state(
            connection, plan_id, memo, plan=plan, tree=trees[plan_id],
            projected=projected, use_open=True, has_later=has_later,
        )
