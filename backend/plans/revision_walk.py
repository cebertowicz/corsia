"""Where the work of a sent-back task went: the walk along revision chains.

A send-back closes a task and carries its work on in one of two ways, and a
chain may mix them:

- The task that was judged gets a revision beside it, linked by
  ``follow_up_of`` and carrying a ``revision_created`` event.
- When that task was delegated, the steps its worker returned are sent back with
  it, in the worker's own plan. None of them gets a revision of its own: the
  worker's one ``Revise:`` step carries on for all of them. The only record of
  it is ``worker_step_id`` on the ``revision_created`` event of the judged
  task's revision.

A send-back is one write, so the first ``revision_created`` event written after
a returned step's ``review_rejected`` event is that send-back's own. It is used
only while the revision is still attached to the worker whose step was closed,
and names a step in that step's plan with the same feedback. Otherwise the step
has no next task: a later send-back with the same feedback is other work.
Nothing here writes.
"""

from __future__ import annotations

import json

#: The newest unarchived revision ``n`` of the task ``{node}``, with the event
#: ``e`` that created it. ``plans.rejection`` reads its columns from here too.
REVISION_FROM = """FROM plan_nodes n
    JOIN plan_node_events e ON e.node_id=n.id AND e.event='revision_created'
    WHERE n.follow_up_of={node} AND n.archived_at IS NULL
    ORDER BY n.rowid DESC LIMIT 1"""

#: The worker's ``Revise:`` step for the returned step ``{node}``.
_WORKER_REVISION = """(SELECT step.id
    FROM plan_node_events rejected
    JOIN plan_nodes closed ON closed.id=rejected.node_id
    JOIN plans worker_plan ON worker_plan.id=closed.plan_id AND worker_plan.owner_kind='thread'
    JOIN plan_node_events created ON created.rowid=(
        SELECT later.rowid FROM plan_node_events later
        WHERE later.rowid>rejected.rowid AND later.event='revision_created'
        ORDER BY later.rowid LIMIT 1)
    JOIN plan_nodes revision ON revision.id=created.node_id
    JOIN plan_nodes step ON step.id=json_extract(created.payload_json,'$.worker_step_id')
        AND step.plan_id=closed.plan_id
    WHERE rejected.node_id={node} AND rejected.event='review_rejected'
        AND revision.spawned_thread_id=worker_plan.owner_id
        AND json_extract(created.payload_json,'$.feedback')
            =json_extract(rejected.payload_json,'$.feedback')
    LIMIT 1)"""


def _next_sql(node: str) -> str:
    """The task that carries on ``node``'s work, or NULL. Its own revision comes first."""
    revision = f"(SELECT n.id {REVISION_FROM.format(node=node)})"
    return f"COALESCE({revision}, {_WORKER_REVISION.format(node=node)})"


def chain_ends(db, node_ids: list[str]) -> dict[str, str]:
    """The newest task of each task's revision chain, or the task itself.

    One statement walks every chain; ``UNION`` visits a task that several chains
    pass through once. A follow-up an acceptance leaves over carries no
    ``revision_created`` event, so it is not followed.
    """
    rows = db.execute(
        f"""WITH RECURSIVE walk(id,next_id) AS (
              SELECT start.value, {_next_sql('start.value')} FROM json_each(?) start
              UNION
              SELECT walk.next_id, {_next_sql('walk.next_id')} FROM walk
               WHERE walk.next_id IS NOT NULL
            )
            SELECT id,next_id FROM walk WHERE next_id IS NOT NULL""",
        (json.dumps(node_ids),),
    ).fetchall()
    following = {str(row["id"]): str(row["next_id"]) for row in rows}
    ends = {}
    for node_id in node_ids:
        end = node_id
        while end in following:
            end = following[end]
        ends[node_id] = end
    return ends
