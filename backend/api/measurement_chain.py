"""The nodes whose usage belongs to one accepted task: its whole chain.

A task's chain is its own attempts (the task and the sent-back attempts it
revises), everything under them in the same plan, and the plan of every worker
thread attached to any of those nodes, recursively. Worker membership is the
plan hierarchy's own rule (``hierarchy.newest_attachment_sql``): a worker plan
belongs to the one node holding its newest attachment, so a reused worker
counts once.

Each node belongs to one task, the nearest accepted task above it. The walk
stops at a node that is itself an accepted task or an attempt of one, so a
nested task keeps its subtree and revision chain and no call is counted twice.
Only a revision with a ``revision_created`` event links to its predecessor: an
accept-with-follow-up successor is new work and does not pull in its source.
"""

from __future__ import annotations

from plans.public import TERMINAL_STATES, delegation_edge_sql, newest_attachment_sql


def revision_attempts(name: str, roots: str) -> str:
    """The ``name(task_id, node_id)`` CTE: each root row, and every revision above it.

    A task's rounds are its attempts, so every count of how many rounds a task took
    reads this one walk: only a revision with a ``revision_created`` event links to its
    predecessor, so an accept-with-follow-up successor is new work and never enters.
    """
    return f"""{name}(task_id, node_id) AS (
          {roots}
          UNION
          SELECT a.task_id, n.follow_up_of FROM {name} a JOIN plan_nodes n ON n.id=a.node_id
          WHERE n.follow_up_of IS NOT NULL
            AND EXISTS (SELECT 1 FROM plan_node_events e WHERE e.node_id=n.id AND e.event='revision_created')
        )"""


def _walk(attempts: str, chain: str, attempt_roots: str, chain_roots: str, stops: str) -> str:
    """The ``attempts`` and ``chain`` CTEs named so, from the given root rows, never entering a node in ``stops``."""
    return f"""
        , {revision_attempts(attempts, attempt_roots)}
        , {chain}(task_id, node_id, plan_id) AS (
          {chain_roots}
          UNION
          SELECT c.task_id, n.id, n.plan_id FROM {chain} c
          JOIN plan_nodes n ON n.plan_id=c.plan_id AND n.parent_id=c.node_id
          WHERE n.id NOT IN ({stops})
          UNION
          SELECT c.task_id, r.id, r.plan_id FROM {chain} c
          CROSS JOIN plan_nodes d ON d.id=c.node_id AND d.spawned_thread_id IS NOT NULL
          CROSS JOIN plans p ON {delegation_edge_sql('d', 'p')}
          CROSS JOIN plan_nodes r ON r.plan_id=p.id AND r.parent_id IS NULL
          WHERE c.node_id={newest_attachment_sql('p')}
            AND r.id NOT IN ({stops})
        )
    """


# The nodes inside a workflow run that this read's tasks can be tested against: one JSON array, the
# ``:run_nodes`` bind of ``chain_ctes(seeded=True)``, bound with the same ``:task_ids`` the chain statement uses.
# ``reach`` is every node the seeds statement can test a task id against, from the read's own ids: it walks
# UP from each (parents within its plan, then the plan hierarchy's own delegation edge to the step that
# attached the plan above -- the same edge the chain walk crosses), and follows FORWARD from every node it
# reaches to its ``revision_created`` successors, because a candidate's up-chain stops at an attempts node
# and the id tested there is that attempts' accepted task, which sits at the end of the forward revision
# chain, not on the up-chain. Each reached node is then kept when a ``workflow_ref`` sits on its own
# in-plan ancestor chain (``up`` walks parents only), which is exactly the old whole-table rule -- a node
# is in a run when it sits under a run's phase in its own plan. The bind holds one ``[node_id, workflow_ref,
# plan_id]`` entry per such node and ancestor run, so ``nested_runs`` can read the node's plan without a walk or a
# join of its own; the second column, ``:run_keys``, holds the same pairs as ``node_id || char(31) || workflow_ref``
# strings, so it can tell whether two runs are of the same workflow by one lookup in a list SQLite builds once. So
# the cost and the binds scale with the tasks the read asks about and their chains, not with every run in the
# table. Both walks end by
# construction: their rows carry no counter, so ``UNION``'s own deduplication stops any cycle in
# ``parent_id`` or ``parent_plan_id``. The statement is a walk of its own because SQLite 3.54 refuses a
# recursive walk read inside the seeds CTE; the main statement keeps the non-recursive
# ``json_each(:run_nodes)`` test.
RUN_NODES_SQL = f"""WITH RECURSIVE reach(node_id) AS (
      SELECT value FROM json_each(:task_ids)
      UNION
      SELECT n.parent_id FROM reach r JOIN plan_nodes n ON n.id=r.node_id
      WHERE n.parent_id IS NOT NULL
      UNION
      SELECT d.id FROM reach r JOIN plan_nodes c ON c.id=r.node_id AND c.parent_id IS NULL
        CROSS JOIN plans p ON p.id=c.plan_id
        CROSS JOIN plan_nodes d ON d.id={newest_attachment_sql('p')} AND d.spawned_thread_id IS NOT NULL
      WHERE {delegation_edge_sql('d', 'p')}
      UNION
      SELECT f.id FROM reach r JOIN plan_nodes f ON f.follow_up_of=r.node_id
      WHERE EXISTS (SELECT 1 FROM plan_node_events e WHERE e.node_id=f.id AND e.event='revision_created')
    ), up(root_id, node_id) AS (
      SELECT node_id, node_id FROM reach
      UNION
      SELECT u.root_id, n.parent_id FROM up u JOIN plan_nodes n ON n.id=u.node_id
      WHERE n.parent_id IS NOT NULL
    )
    SELECT json_group_array(json_array(root_id, workflow_ref, plan_id)),
      json_group_array(root_id || char(31) || workflow_ref) FROM (
      SELECT DISTINCT u.root_id, n.workflow_ref, n.plan_id FROM up u JOIN plan_nodes n ON n.id=u.node_id
      WHERE n.workflow_ref IS NOT NULL)"""


def _own_run_guard() -> tuple[str, str]:
    """The ``nested_runs`` joins and condition of the seeds exclusion: the reaching accepted task ``t`` is in the
    candidate ``a``'s plan, or in a run of the same workflow as one ``a`` sits in.

    ``x`` is a run ``t`` sits in (an ancestor in t's own plan, so its plan is t's). Whether ``a`` sits in a run of
    ``x``'s workflow is one lookup of ``a``'s ``node || char(31) || workflow`` key in ``:run_keys``: an uncorrelated
    ``IN`` list SQLite builds once and probes, so the guard reads the bind once, not once per row. A second
    ``json_each(:run_nodes)`` join here can use no index, and scans the whole bind for every row that reaches it.
    Keep it to this one table: SQLite 3.54 refuses the statement as nested too deep with one more table, or a
    correlated subquery, in ``seeds``.
    """
    same_workflow = "a.task_id || char(31) || json_extract(x.value, '$[1]') IN (SELECT value FROM json_each(:run_keys))"
    return "JOIN plan_nodes pa ON pa.id=a.task_id", f"AND (json_extract(x.value, '$[2]')=pa.plan_id OR {same_workflow})"


def chain_ctes(*, only_tasks: bool = False, seeded: bool = False, nested_runs: bool = False) -> str:
    """CTEs ``chain(task_id, node_id, plan_id)`` for the accepted tasks in the grain's range.

    Append to ``scope_cte() + outcome_ctes(grain, limited_to_range=False)``. Stopping
    at accepted tasks of every period, not only the queried ones, keeps a
    task's figure the same whichever periods are read. With ``only_tasks`` the walk starts
    only from the task ids in the ``:task_ids`` JSON array; every accepted task still
    stops it, so a task's chain is the same either way.

    With ``seeded`` (which needs ``only_tasks``) the ``:task_ids`` tasks that are terminal but not accepted
    outcomes (failed, closed, corrected, or accepted outside the scope), that no accepted task's chain reaches
    and that were not sent back for a revision, are also walked as ``seed_chain(task_id, node_id, plan_id)``
    by the same recursion, each as ``seeds(task_id, settled_at)`` (its first terminal time, the cut-off a
    caller reads its usage to, from the first acceptance for an accepted one). Whether a task is reached is read by
    walking up from it to its first accepted attempt (through parents and delegating nodes), so it never depends on
    which tasks are in ``:task_ids``. A task that an accepted task's chain reaches is still a seed when no reaching
    accepted task sits inside a workflow run (it or an ancestor in its plan has a ``workflow_ref``): no run counts
    its calls then, so the run it belongs to may price them. A seed's walk stops at accepted tasks and at other
    seeds' attempts; the accepted walk is unchanged, and seed chains are read only by the run pricing that asked
    for them, never added to an accepted task's figure.

    With ``nested_runs`` a task is withheld only when a reaching accepted task in a run sits in the task's own
    plan or in a run of the same workflow as the task's: a task that only an accepted step of another workflow's
    run in another plan reaches (through a delegation edge) is a nested run's, done by a helper for that run, and
    is still a seed. That run is then priced in its own workflow while the delegating step's figure keeps it
    rolled up; each workflow's figures are its own, and no reader adds run costs across workflows. Inside one
    plan the guard stands, so a failed task under an accepted task of the same run is counted once, in the
    accepted task's chain; and a nested run of the delegating run's own workflow stays unknown, as it does
    inside one plan, so that workflow's sums never hold its calls twice.

    ``seeded`` also needs ``:run_nodes`` and ``:run_keys``, the two JSON arrays :data:`RUN_NODES_SQL` returns for
    the same ``:task_ids``,
    read beforehand in its own statement: SQLite 3.54 refuses this statement when any recursive walk is read
    inside ``seeds`` ("no such table" or "VIEWs and/or subqueries nested too deep"), while 3.53 and earlier
    accept it.
    """
    seed = "AND a.task_id IN (SELECT value FROM json_each(:task_ids))" if only_tasks else ""
    own_run_joins, own_run = _own_run_guard() if nested_runs else ("", "")
    accepted = _walk(
        "attempts", "chain", "SELECT id, id FROM outcome_rows",
        f"""SELECT a.task_id, a.node_id, m.plan_id FROM attempts a JOIN outcome_rows o ON o.id=a.task_id
          JOIN plan_nodes m ON m.id=a.node_id
          WHERE o.period IS NOT NULL {seed}""",
        "SELECT node_id FROM attempts")
    if not seeded:
        return accepted
    terminal = ",".join(f"'{state}'" for state in sorted(TERMINAL_STATES))
    return accepted + f"""
        , seed_candidates(task_id, settled_at) AS (
          SELECT n.id, COALESCE((SELECT MIN(e.created_at) FROM plan_node_events e WHERE e.node_id=n.id
            AND (e.new_state=n.state OR (n.state IN ('accepted','accepted_with_followup')
              AND e.new_state IN ('accepted','accepted_with_followup')))), n.updated_at)
          FROM plan_nodes n WHERE n.id IN (SELECT value FROM json_each(:task_ids))
            AND n.state IN ({terminal}) AND n.id NOT IN (SELECT id FROM outcome_rows)
            AND NOT EXISTS (SELECT 1 FROM plan_nodes r WHERE r.follow_up_of=n.id
              AND EXISTS (SELECT 1 FROM plan_node_events e WHERE e.node_id=r.id AND e.event='revision_created'))
        ), above(task_id, node_id) AS (
          SELECT task_id, task_id FROM seed_candidates
          UNION
          SELECT a.task_id, c.parent_id FROM above a JOIN plan_nodes c ON c.id=a.node_id
          WHERE c.parent_id IS NOT NULL AND a.node_id NOT IN (SELECT node_id FROM attempts)
          UNION
          SELECT a.task_id, d.id FROM above a JOIN plan_nodes c ON c.id=a.node_id AND c.parent_id IS NULL
          CROSS JOIN plans p ON p.id=c.plan_id
          CROSS JOIN plan_nodes d ON d.id={newest_attachment_sql('p')} AND d.spawned_thread_id IS NOT NULL
          WHERE {delegation_edge_sql('d', 'p')} AND a.node_id NOT IN (SELECT node_id FROM attempts)
        ), seeds(task_id, settled_at) AS (
          SELECT task_id, settled_at FROM seed_candidates WHERE task_id NOT IN (
            SELECT a.task_id FROM above a JOIN attempts t ON t.node_id=a.node_id
            JOIN outcome_rows o ON o.id=t.task_id
            JOIN json_each(:run_nodes) x ON json_extract(x.value, '$[0]')=t.task_id
            {own_run_joins}
            WHERE o.period IS NOT NULL {own_run})
        )""" + _walk(
        "seed_attempts", "seed_chain", "SELECT task_id, task_id FROM seeds",
        "SELECT a.task_id, a.node_id, m.plan_id FROM seed_attempts a JOIN plan_nodes m ON m.id=a.node_id",
        "SELECT node_id FROM attempts UNION SELECT node_id FROM seed_attempts")
