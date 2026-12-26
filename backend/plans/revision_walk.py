"""Where the work of a sent-back task went: the walk along revision chains.

A send-back closes a task and carries its work on in that task's revision,
linked by ``follow_up_of`` and carrying a ``revision_created`` event. The work
done beneath the task goes on there too, though none of those steps gets a
revision of its own. So a settled step's work goes on from whatever was sent
back, the nearest first:

- the step itself;
- an item above it in the same plan;
- the hand-over its worker did it under. The worker's one ``Revise:`` step
  carries on for every step it had settled under that hand-over, whether the
  step was up for review or already done. The only record of it is
  ``worker_step_id`` on the ``revision_created`` event of the handed task's
  revision.

An open step is where its own work is. A chain may mix all three.

A worker holds one hand-over at a time, so a settled step was done under the
newest one its plan had been given when it closed. A send-back closes the steps
it returned before it hands the revision over, so those still count under the
hand-over that was judged. The revision counts only while it is attached to the
same worker; otherwise the step has no next task.
Nothing here writes.
"""

from __future__ import annotations

import json
from bisect import bisect_left
from collections import defaultdict

from plans.node_states import _TERMINAL_STATES

#: The newest unarchived revision ``n`` of the task ``{node}``, with the event
#: ``e`` that created it. ``plans.rejection`` reads its columns from here too.
REVISION_FROM = """FROM plan_nodes n
    JOIN plan_node_events e ON e.node_id=n.id AND e.event='revision_created'
    WHERE n.follow_up_of={node} AND n.archived_at IS NULL
    ORDER BY n.rowid DESC LIMIT 1"""

#: Two kinds of row. ``handed`` 1: a hand-over to a worker's plan, by the event that
#: made it, with the ``Revise:`` step its send-back opened there, if any. ``handed`` 0:
#: a task the walk can reach, with its parent, its revision and the event that settled
#: it. Each is read once, however many steps share it; ``UNION`` visits a task once.
#: ``CROSS JOIN`` keeps the given tasks' plans outermost: with no ANALYZE the planner
#: otherwise starts from every plan an agent owns.
_READ = f"""WITH RECURSIVE
    handed(plan_id,event_row,step_id) AS MATERIALIZED (
      SELECT worker_plan.id, attached.rowid,
             (SELECT step.id FROM plan_nodes revision
                JOIN plan_node_events created ON created.node_id=revision.id AND created.event='revision_created'
                JOIN plan_nodes step ON step.id=json_extract(created.payload_json,'$.worker_step_id')
                 AND step.plan_id=worker_plan.id
               WHERE revision.id=(SELECT n.id {REVISION_FROM.format(node='task.id')})
                 AND revision.spawned_thread_id=worker_plan.owner_id
               LIMIT 1)
        FROM (SELECT DISTINCT own.plan_id FROM json_each(:ids) start CROSS JOIN plan_nodes own ON own.id=start.value) given
        CROSS JOIN plans worker_plan ON worker_plan.id=given.plan_id AND worker_plan.owner_kind='thread'
        CROSS JOIN plan_nodes task ON task.spawned_thread_id=worker_plan.owner_id
        CROSS JOIN plan_node_events attached ON attached.node_id=task.id AND attached.event='spawned_thread_attached'
         AND json_extract(attached.payload_json,'$.child_plan_id')=worker_plan.id
    ),
    walk(id) AS (
      SELECT start.value FROM json_each(:ids) start
      UNION SELECT handed.step_id FROM handed
      UNION SELECT above.parent_id FROM walk JOIN plan_nodes above ON above.id=walk.id
      UNION SELECT (SELECT n.id {REVISION_FROM.format(node='walk.id')}) FROM walk
    )
    SELECT 0 AS handed, task.id, task.plan_id, task.parent_id, task.state,
           (SELECT n.id {REVISION_FROM.format(node='task.id')}) AS revision_id,
           (SELECT MAX(closing.rowid) FROM plan_node_events closing
             WHERE closing.node_id=task.id AND closing.new_state=task.state) AS event_row
      FROM walk JOIN plan_nodes task ON task.id=walk.id
    UNION ALL
    SELECT 1, step_id, plan_id, NULL, NULL, NULL, event_row FROM handed
    ORDER BY handed, event_row"""


def _next(task, tasks: dict, hand_overs: dict) -> str | None:
    """The task that carries on ``task``'s work, or None."""
    if task["revision_id"] is not None:
        return str(task["revision_id"])
    if task["state"] not in _TERMINAL_STATES:
        return None
    above = tasks.get(task["parent_id"])
    while above is not None:
        if above["revision_id"] is not None:
            return str(above["revision_id"])
        above = tasks.get(above["parent_id"])
    if task["event_row"] is None:
        return None
    given, steps = hand_overs[task["plan_id"]]
    newest = bisect_left(given, task["event_row"]) - 1
    return steps[newest] if newest >= 0 else None


def chain_ends(db, node_ids: list[str]) -> dict[str, str]:
    """The newest task of each task's revision chain, or the task itself.

    One statement reads every chain, and its cost grows with the tasks and the
    hand-overs added together. A follow-up an acceptance leaves over carries no
    ``revision_created`` event, so it is not followed.
    """
    tasks: dict = {}
    # Each plan's hand-overs in the order they were made: the events, and the steps.
    hand_overs: dict = defaultdict(lambda: ([], []))
    for row in db.execute(_READ, {"ids": json.dumps(node_ids)}):
        if row["handed"]:
            given, steps = hand_overs[row["plan_id"]]
            given.append(row["event_row"])
            steps.append(row["id"])
        else:
            tasks[row["id"]] = row
    ends = {}
    for node_id in node_ids:
        end, passed = node_id, set()
        # ``passed`` ends the walk on any loop: a revision stored beneath the item it revises.
        while end in tasks and end not in passed:
            passed.add(end)
            end = _next(tasks[end], tasks, hand_overs) or end
        ends[node_id] = end
    return ends
