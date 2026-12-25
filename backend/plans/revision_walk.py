"""Where the work of a sent-back task went: the walk along revision chains.

A send-back closes a task and carries its work on in one of two ways, and a
chain may mix them:

- The task that was judged gets a revision beside it, linked by
  ``follow_up_of`` and carrying a ``revision_created`` event.
- When that task was delegated, the hand-over is what is sent back, so the work
  of every step the worker had settled under it goes on, whether the step was up
  for review or already done. None of them gets a revision of its own: the
  worker's one ``Revise:`` step carries on for all of them. The only record of
  it is ``worker_step_id`` on the ``revision_created`` event of the handed
  task's revision.

A worker holds one hand-over at a time, so a settled step was done under the
newest one its plan had been given when it closed. A send-back closes the steps
it returned before it hands the revision over, so those still count under the
hand-over that was judged. The revision counts only while it is attached to the
same worker; otherwise the step has no next task.
Nothing here writes.
"""

from __future__ import annotations

import json

from plans.node_states import _TERMINAL_STATES

#: The newest unarchived revision ``n`` of the task ``{node}``, with the event
#: ``e`` that created it. ``plans.rejection`` reads its columns from here too.
REVISION_FROM = """FROM plan_nodes n
    JOIN plan_node_events e ON e.node_id=n.id AND e.event='revision_created'
    WHERE n.follow_up_of={node} AND n.archived_at IS NULL
    ORDER BY n.rowid DESC LIMIT 1"""

_SETTLED = ",".join(f"'{state}'" for state in sorted(_TERMINAL_STATES))

#: The task whose hand-over the worker's settled step ``done`` was done under.
_HANDED = """(SELECT handed.id FROM plan_nodes handed
    JOIN plan_node_events attached ON attached.node_id=handed.id
        AND attached.event='spawned_thread_attached'
    WHERE handed.spawned_thread_id=worker_plan.owner_id
        AND json_extract(attached.payload_json,'$.child_plan_id')=worker_plan.id
        AND attached.rowid<(SELECT MAX(closing.rowid) FROM plan_node_events closing
            WHERE closing.node_id=done.id AND closing.new_state=done.state)
    ORDER BY attached.rowid DESC LIMIT 1)"""

#: The worker's ``Revise:`` step for its settled step ``{node}``.
_WORKER_REVISION = f"""(SELECT step.id
    FROM plan_nodes done
    JOIN plans worker_plan ON worker_plan.id=done.plan_id AND worker_plan.owner_kind='thread'
    JOIN plan_nodes revision ON revision.id=(SELECT n.id {REVISION_FROM.format(node=_HANDED)})
        AND revision.spawned_thread_id=worker_plan.owner_id
    JOIN plan_node_events created ON created.node_id=revision.id AND created.event='revision_created'
    JOIN plan_nodes step ON step.id=json_extract(created.payload_json,'$.worker_step_id')
        AND step.plan_id=done.plan_id
    WHERE done.id={{node}} AND done.state IN ({_SETTLED})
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
