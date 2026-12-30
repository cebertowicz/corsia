"""The steps of one workflow run, read from any one of them."""

from __future__ import annotations

from plans.node_states import unarchived_sql

#: By plan and parent (``idx_plan_nodes_tree``). A nested run's steps sit under their own phase, so they are not here.
OTHER_STEPS_SQL = f"""SELECT n.id, n.title FROM plan_nodes own CROSS JOIN plan_nodes n
    ON n.plan_id = own.plan_id AND n.parent_id = own.parent_id
    WHERE own.id = ? AND own.workflow_step IS NOT NULL AND n.id <> own.id
    AND n.workflow_step IS NOT NULL AND {unarchived_sql('n')}"""


def other_steps(db, node_id: str) -> dict[str, str]:
    """The title of every other unarchived step of the run ``node_id`` is a step of, by id."""
    return {str(row["id"]): str(row["title"]) for row in db.execute(OTHER_STEPS_SQL, (node_id,))}
