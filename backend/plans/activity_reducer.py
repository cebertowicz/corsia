"""Pure reducers shared by the compact Activity projection."""

from __future__ import annotations

from dataclasses import dataclass, field

from plans import (
    admission_projection,
    node_states,
    not_moving,
    operator_display_state,
    operator_node_state,
    operator_nodes,
    operator_stopped,
    parked_work,
    projections,
    service,
    wait_causes,
)
from plans.models import PlanState, Progress


@dataclass(frozen=True)
class ReducedNode:
    condition: str
    review_kind: str | None
    bucket: str
    label_key: str
    tone_key: str
    child_active: bool
    child_working: bool
    executor_stalled: bool
    quiet_block: bool
    liveness_quiet: bool
    requires_user_action: bool
    user_blocker: bool
    user_pause: bool
    wait_deadline: str | None
    wait_deadline_latest: str | None
    # Every cause admission sees for the row, the same list the full read gives
    # parked_work, so both reads park the same commitments.
    causes: tuple[dict, ...] = field(default=(), compare=False)


def _execution_facts(
    row: dict, plan: dict, *, decision_wait: bool, child_cause: dict | None,
) -> tuple[str, list[dict], bool, bool, bool, bool]:
    causes = [*admission_projection.intrinsic_cause_facts(row, plan), *row["causes"]]
    if decision_wait:
        causes.append({"kind": "waiting", "reason_key": "decision"})
    if child_cause is not None:
        causes.append(child_cause)
    condition = admission_projection.condition_from_causes(
        str(row["state"]), str(plan["state"]), causes, selected=row["attempt_id"] is not None,
    )
    child_active = not_moving.child_running(causes)
    child_working = wait_causes.working_child({"causes": causes}) is not None
    quiet_block = operator_node_state.display_quiet_from_causes(condition, causes)
    liveness_quiet = operator_node_state.quiet_from_causes(
        condition, causes, row["own_prerequisite_ids"],
    )
    return condition, causes, child_active, child_working, quiet_block, liveness_quiet


def _terminal_node(state: str, review_kind: str | None) -> ReducedNode:
    """Return the only compact facts a terminal lifecycle state can expose."""
    display = operator_display_state.TERMINAL_DISPLAY[state]
    return ReducedNode(
        condition="terminal",
        review_kind=review_kind,
        bucket=operator_node_state.leaf_bucket_from_facts(
            state, "terminal", review_kind, display_label=display["label_key"],
        ),
        label_key=display["label_key"],
        tone_key=display["tone_key"],
        child_active=False,
        child_working=False,
        executor_stalled=False,
        quiet_block=False,
        liveness_quiet=False,
        requires_user_action=False,
        user_blocker=False,
        user_pause=False,
        wait_deadline=None,
        wait_deadline_latest=None,
    )


def reduce_node(
    row: dict, plan: dict, *, review_kind: str | None, decision_wait: bool,
    child_cause: dict | None, executor_stop_fact: dict | None,
) -> ReducedNode:
    """Reduce compact canonical facts into one node's Activity state."""
    state = str(row["state"])
    if state in service._TERMINAL_STATES:
        # Terminal lifecycle state has higher precedence than every live fact.
        return _terminal_node(state, review_kind)
    condition, causes, child_active, child_working, quiet_block, liveness_quiet = _execution_facts(
        row, plan, decision_wait=decision_wait, child_cause=child_cause,
    )
    paused = operator_display_state.plan_defers_asks(plan["state"])
    node_paused = bool(row["has_user_pause"])
    asks_user = operator_display_state.asks_user_from_facts(
        str(row["state"]),
        condition,
        None if row["assignee"] is None else str(row["assignee"]),
        review_kind,
        has_attention=bool(row["has_attention"]),
        causes=causes,
    )
    needs_user = asks_user and not operator_display_state.ask_deferred(
        plan_paused=paused, node_paused=node_paused, later=bool(row["later"]),
    )
    stopped_reason = operator_stopped.reason_from_facts(
        executor_stop_fact,
        plan_id=str(plan["id"]),
        node_id=str(row["id"]),
        attempt_id=None if row["attempt_id"] is None else str(row["attempt_id"]),
        condition=condition,
    )
    display = operator_node_state.display_from_facts(
        str(row["state"]),
        condition,
        review_kind,
        asks_user=asks_user,
        later=bool(row["later"]),
        child_working=child_working,
        executor_stopped=stopped_reason is not None,
        page_claim_held=bool(row.get("page_claim_held")),
    )
    shown = operator_node_state.shown_condition_from_facts(
        condition, label=display["label_key"], child_working=child_working,
        quiet_block=quiet_block, unactionable_user_block=bool(row["has_user_block"]) and not needs_user,
        page_claim_held=bool(row.get("page_claim_held")),
    )
    bucket = operator_node_state.leaf_bucket_from_facts(
        str(row["state"]),
        shown,
        review_kind,
        display_label=display["label_key"],
        child_working=child_working,
        quiet_block=quiet_block,
        unactionable_user_block=bool(row["has_user_block"]) and not needs_user,
        plan_paused=paused,
        node_paused=node_paused,
        later=bool(row["later"]),
    )
    return ReducedNode(
        condition=condition,
        review_kind=review_kind,
        bucket=bucket,
        label_key=display["label_key"],
        tone_key=display["tone_key"],
        child_active=child_active,
        child_working=child_working,
        executor_stalled=executor_stop_fact is not None and "stalled" in executor_stop_fact,
        quiet_block=quiet_block,
        liveness_quiet=liveness_quiet,
        requires_user_action=needs_user,
        user_blocker=bool(row["has_user_block"]),
        user_pause=bool(row["has_user_pause"]),
        wait_deadline=row["wait_deadline"],
        wait_deadline_latest=row["wait_deadline_latest"],
        causes=tuple(causes),
    )


def distribution_counts(rows: list[dict], reduced: dict[str, ReducedNode]):
    """Share canonical node facts and avoid unused branch summaries."""
    buckets = {node_id: item.bucket for node_id, item in reduced.items()}
    work = node_states.work_ids(rows)
    parents = node_states.parent_ids(rows, work=work)
    leaves = node_states.leaves(rows, work=work, parents=parents)
    counts = operator_nodes.distribution_from_buckets(
        rows, buckets, work=work, parents=parents, include_branches=False,
    )[1]
    return leaves, parents, counts


def plan_state(
    plan: dict, rows: list[dict], reduced: dict[str, ReducedNode], *,
    leaves: list[dict] | None = None, parents: set[str] | None = None,
) -> PlanState:
    """Reduce compact node states into canonical plan progress and motion."""
    if leaves is None:
        leaves = node_states.leaves(rows)
    counted = node_states.in_play(rows, leaf_rows=leaves, parents=parents)
    open_leaves = [row for row in leaves if row["state"] not in service._TERMINAL_STATES]
    incomplete = [reduced[str(row["id"])] for row in open_leaves]
    conditions = [item.condition for item in incomplete]
    delegated_moving = any(item.child_working for item in incomplete)
    moving = any(
        item.condition == "running" and not item.executor_stalled
        for item in incomplete
    ) or delegated_moving
    held = any(item.condition == "blocked" and not item.liveness_quiet for item in incomplete)
    return PlanState(
        progress=Progress(
            done=sum(row["state"] in service._ACCEPTED_STATES for row in counted),
            total=len(counted),
            open=sum(row["state"] not in service._TERMINAL_STATES for row in counted),
            liveness=projections.progress_liveness(
                plan, conditions, moving=moving, held=held,
            ),
        ),
        moving=moving,
        delegated_moving=delegated_moving,
        parked_commitments=parked_work.parked_commitments(
            open_leaves,
            {
                str(row["id"]): "running" if item.child_working else item.condition
                for row, item in zip(open_leaves, incomplete)
            },
            {str(row["id"]): list(item.causes) for row, item in zip(open_leaves, incomplete)},
        ),
    )


def priority_at(
    plan: dict,
    display: dict,
    rows: list[dict],
    reduced: dict[str, ReducedNode],
) -> str:
    """Return when the concrete user ask last changed, else plan recency."""
    if display["label_key"] != "needs_you":
        return str(plan["updated_at"])
    values = [
        str(row["updated_at"])
        for row in rows
        if reduced[str(row["id"])].requires_user_action
    ]
    return max(values, default=str(plan["updated_at"]))
