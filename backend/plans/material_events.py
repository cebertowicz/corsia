"""Writer-side durable material deltas for structured plan mutations."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

import plans.node_states as node_states
import plans.node_waits as node_waits
import plans.service as service

#: The runs that ended inside the open ``telling_run_ends_last`` block, with the state their waiters read before.
_ENDED: ContextVar[dict[str, str] | None] = ContextVar("plan_runs_ended", default=None)


def blocked_snapshot(connection, node_ids) -> dict[str, bool]:
    """Capture dependency-derived blocked truth before a writer mutation."""

    snapshot = {}
    for node_id in dict.fromkeys(node_ids):
        row = service._node_row(connection, node_id)
        snapshot[node_id] = node_waits.waits_on_dependency(
            connection, node_id, row["state"]
        )
    return snapshot


def transition_affected_nodes(connection, node_id: str) -> tuple[str, ...]:
    """Return the transitioned node and direct dependency consumers it affects."""

    rows = connection.execute(
        """SELECT node_id FROM plan_node_dependencies
           WHERE depends_on_node_id=? ORDER BY node_id""",
        (node_id,),
    ).fetchall()
    return tuple(dict.fromkeys([node_id, *(row["node_id"] for row in rows)]))


def transition_before(connection, node, *, ends: bool):
    """A transition's snapshot: its own and its dependents' blocked truth, and, when it
    ends ``node``'s work, the workflow runs above it that work waits on (``phases_waited_on``)."""
    affected = transition_affected_nodes(connection, node["id"])
    phases = phases_waited_on(connection, node["parent_id"], skip=affected) if ends else ({}, {})
    return blocked_snapshot(connection, affected), phases


def settle_transition(connection, before, *, actor_id: str | None, provenance: str, causal_event_id: str) -> None:
    """The deltas of ``transition_before``'s snapshot, once the transition is written."""
    blocked, phases = before
    settle_blocked_deltas(
        connection, blocked, actor_id=actor_id, provenance=provenance, causal_event_id=causal_event_id,
    )
    settle_phases_waited_on(
        connection, phases, actor_id=actor_id, provenance=provenance, causal_event_id=causal_event_id,
    )


def phases_waited_on(
    connection, parent_id: str | None, *, skip=(),
) -> tuple[dict[str, str], dict[str, bool]]:
    """Each unsettled workflow run at or above ``parent_id`` that work waits on, with the state its
    waiters read (``node_waits.prerequisite_state_sql``), and those waiters' blocked truth, before a write (#3145).

    A run's phase keeps its stored state when the run ends, so the write that ends it --
    its last open step settling or leaving, which records the end -- takes this snapshot and
    hands it to ``settle_phases_waited_on``. ``skip`` holds dependents the caller already snapshots.
    """
    if parent_id is None:
        return {}, {}
    states = {
        str(row["id"]): str(row["state"]) for row in connection.execute(
            f"""WITH RECURSIVE up(id) AS (
                    SELECT ? UNION ALL
                    SELECT a.parent_id FROM up CROSS JOIN plan_nodes a ON a.id=up.id WHERE a.parent_id IS NOT NULL
                )
                SELECT p.id,{node_waits.prerequisite_state_sql(connection, 'p')} AS state
                FROM up CROSS JOIN plan_nodes p ON p.id=up.id
                WHERE p.kind='phase' AND p.workflow_ref IS NOT NULL AND {node_states.open_sql('p')}
                  AND EXISTS (SELECT 1 FROM plan_node_dependencies d WHERE d.depends_on_node_id=p.id)""",
            (parent_id,),
        )
    }
    waiting = [
        str(row["node_id"]) for row in connection.execute(
            "SELECT DISTINCT node_id FROM plan_node_dependencies WHERE depends_on_node_id IN (SELECT value FROM json_each(?))"
            " ORDER BY node_id",
            (node_waits.encoded_ids(states),),
        )
    ]
    blocked = blocked_snapshot(connection, [node_id for node_id in waiting if node_id not in set(skip)])
    return states, blocked


def settle_phases_waited_on(
    connection, before: tuple[dict[str, str], dict[str, bool]], *,
    actor_id: str | None, provenance: str, causal_event_id: str,
) -> None:
    """After the write, release and tell what waits on each workflow run that just ended.

    The same two effects a prerequisite's own transition has: the blocked deltas on its
    dependents, then ``cross_plan.prerequisite_settled`` for work in other plans, which
    ``telling_run_ends_last`` puts off to the end of its block.
    """
    states, blocked = before
    settle_blocked_deltas(
        connection, blocked, actor_id=actor_id, provenance=provenance, causal_event_id=causal_event_id,
    )
    ended = _ENDED.get()
    if ended is None:
        _tell_ended(connection, states, actor_id=actor_id, provenance=provenance)
    else:
        ended.update({phase_id: prior for phase_id, prior in states.items() if phase_id not in ended})


@contextmanager
def telling_run_ends_last(connection, *, actor_id: str | None, provenance: str) -> Iterator[None]:
    """Around writes that settle a workflow run's steps and may then settle the run itself.

    The last step records the run's end, and settling the run then tells its own outcome (a close,
    a failure), so telling the end at that step would send news the next write replaces. Inside the
    block no end is told; after it, each run still unsettled that ended in it is. A block inside another
    leaves a failed end to the outer one, whose later writes may still settle that run (#5430). It tells a
    completed one itself: settling a completed run is no news, and archiving it tells nobody.
    """
    ended: dict[str, str] = {}
    outer = _ENDED.set(ended)
    try:
        yield
    finally:
        _ENDED.reset(outer)
    _tell_ended(connection, ended, actor_id=actor_id, provenance=provenance, failed_to=_ENDED.get())


def completed_before(connection, node_id: str) -> bool:
    """Whether ``node_id`` is a workflow run that completed before the writes now settling it.

    Closing such a run is no news of its own: what waits on it was freed when it completed. An end
    recorded inside the open ``telling_run_ends_last`` block is the close's own doing and doesn't count.
    """
    from plans import run_end

    prior = (_ENDED.get() or {}).get(node_id)
    if prior is not None:
        return prior in service._ACCEPTED_STATES
    return run_end.records(connection, [node_id]).get(node_id, {}).get("outcome") == "completed"


def _tell_ended(
    connection, states: dict[str, str], *, actor_id: str | None, provenance: str,
    failed_to: dict[str, str] | None = None,
) -> None:
    """Tell what waits on each run in ``states`` that ended since. One settled itself told its own outcome.

    ``failed_to`` is the enclosing block's runs, when there is one: a failed end goes there untold.
    """
    from plans.cross_plan import prerequisite_settled

    for phase_id, prior in states.items():
        row = connection.execute(
            f"SELECT {node_waits.prerequisite_state_sql(connection, 'p')} AS state FROM plan_nodes p"
            f" WHERE p.id=? AND {node_states.open_sql('p')}", (phase_id,),
        ).fetchone()
        if row is None or row["state"] == prior or row["state"] not in service._TERMINAL_STATES:
            continue
        if failed_to is not None and row["state"] not in service._ACCEPTED_STATES:
            failed_to.setdefault(phase_id, prior)
        else:
            prerequisite_settled(connection, phase_id, actor_id=actor_id, provenance=provenance)


def settle_blocked_deltas(
    connection,
    before: dict[str, bool],
    *,
    actor_id: str | None,
    provenance: str,
    causal_event_id: str,
) -> None:
    """Append only actual blocked false/true writer-side deltas."""

    for node_id, prior in before.items():
        row = service._node_row(connection, node_id)
        current = node_waits.waits_on_dependency(connection, node_id, row["state"])
        if current == prior:
            continue
        service._event(
            connection,
            node_id,
            "blocked_raised" if current else "blocked_cleared",
            actor_id=actor_id,
            provenance=provenance,
            causal_event_id=causal_event_id,
            payload={"blocked": current},
        )
