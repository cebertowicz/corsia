"""A page task reads as working while a run of its agent has the page.

The fact is display only: the full and compact reads show the row working, and admission,
eligibility and selection read nothing of it, so the main run keeps (or can take) the page task.
"""

from __future__ import annotations

from plans import activity_facts, activity_reducer, admission, operator_node_state, operator_projection, service
from plans import selection_validity
from tests.test_plan_activity_index import _actor, _task, db  # noqa: F401  (fixture)
from tests.test_plan_activity_owner_parity import assert_header_parity


def _claim(db, node_id: str, *, holder: str = "fork", fork_id: str | None = "fork-1"):
    db.execute(
        "INSERT INTO doc_page_claims(node_id,thread_id,holder,fork_id,claimed_at,blocked_by) VALUES (?,?,?,?,'t',?)",
        (node_id, "moving", holder, fork_id, "usage_limit" if holder == "blocked" else None),
    )


def _release(db, node_id: str):
    db.execute("DELETE FROM doc_page_claims WHERE node_id=?", (node_id,))


def _page_task(db):
    plan = service.ensure_plan("thread", "moving", db=db)
    task = _task(plan.id, "Answer the comments on Design.md", db=db)
    service.transition_node(task.id, "active", db=db)
    return plan, task


def _full(db, node_id: str) -> dict:
    full = operator_projection.read_thread("moving", actor=_actor(), db=db)
    return next(node for node in full["plans"][0]["nodes"] if node["id"] == node_id)


def _compact(db, plan, node_id: str) -> activity_reducer.ReducedNode:
    rows = activity_facts.compact_nodes([plan.id], db=db)[plan.id]
    row = next(row for row in rows if row["id"] == node_id)
    plan_row = dict(db.execute("SELECT * FROM plans WHERE id=?", (plan.id,)).fetchone())
    return activity_reducer.reduce_node(
        row, plan_row, review_kind=None, decision_wait=False, child_cause=None, executor_stop_fact=None,
    )


def _shown(db, plan, node_id: str) -> tuple:
    node, reduced = _full(db, node_id), _compact(db, plan, node_id)
    return (
        node["display"]["label_key"], operator_node_state.shown_condition(node), operator_node_state.leaf_bucket(node),
        reduced.label_key, reduced.bucket,
    )


def test_a_page_task_whose_page_a_side_run_holds_reads_working_and_reads_as_before_after_release(db):
    plan, task = _page_task(db)
    before = _shown(db, plan, task.id)
    assert before == ("waiting", "ready", "pending_ready", "waiting", "pending_ready")

    _claim(db, task.id)
    assert _shown(db, plan, task.id) == ("working", "running", "active", "working", "active")
    # Admission's own condition is unchanged: only the shown state reads the claim.
    assert _full(db, task.id)["execution"]["condition"] == "ready"
    detailed, row = assert_header_parity(db, plan.id)
    assert row["display"]["label_key"] == "working"

    _release(db, task.id)
    assert _shown(db, plan, task.id) == before


def test_a_blocked_row_is_no_run_and_does_not_read_working(db):
    plan, task = _page_task(db)
    _claim(db, task.id, holder="blocked", fork_id=None)
    assert _shown(db, plan, task.id)[:2] == ("waiting", "ready")


def test_a_main_claim_with_no_running_turn_reads_waiting(db):
    """Main holds the page between turns: its own condition says whether it moves, not the claim."""
    plan, task = _page_task(db)
    _claim(db, task.id, holder="main", fork_id=None)
    assert _shown(db, plan, task.id) == ("waiting", "ready", "pending_ready", "waiting", "pending_ready")


def test_fifty_page_tasks_cost_one_claim_query_on_each_read(db):
    plan = service.ensure_plan("thread", "moving", db=db)
    tasks = [_task(plan.id, f"Page {index}", db=db) for index in range(50)]
    for task in tasks[::2]:
        _claim(db, task.id, fork_id=f"fork-{task.id}")
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        operator_projection.read_thread("moving", actor=_actor(), db=db)
        full_reads = sum("doc_page_claims" in sql for sql in statements)
        statements.clear()
        activity_facts.compact_nodes([plan.id], db=db)
        compact_reads = sum("doc_page_claims" in sql for sql in statements)
    finally:
        db.set_trace_callback(None)
    assert (full_reads, compact_reads) == (1, 1)


def test_main_holding_the_page_keeps_its_selection_of_the_page_task(db):
    plan, task = _page_task(db)
    admission.select(task.id, actor_id="moving", provenance="test", db=db)
    _claim(db, task.id, holder="main", fork_id=None)

    selection = selection_validity.attributed_selection(db, "moving")
    assert selection is not None and str(selection["node_id"]) == task.id
    assert _full(db, task.id)["execution"]["condition"] == "running"


def test_main_can_select_the_page_task_while_a_side_run_holds_its_page(db):
    plan, task = _page_task(db)
    _claim(db, task.id)
    node = service._node_row(db, task.id)
    assert selection_validity.eligible(db, node, service._plan_row(db, plan.id))

    admission.select(task.id, actor_id="moving", provenance="test", db=db)
    selection = selection_validity.attributed_selection(db, "moving")
    assert selection is not None and str(selection["node_id"]) == task.id


# What dev's shown_condition gives a parent row (it has branch_progress) for every label x
# condition, per cause and ask; generated from origin/dev's source. Columns: _CONDITIONS order.
_DEV_PARENT_GRID = """\
none 0 working: running waiting blocked review ready paused
none 0 waiting: waiting waiting blocked review ready paused
none 0 needs_you: running waiting blocked review ready paused
none 0 finished: running waiting blocked review ready paused
none 1 working: running waiting blocked review ready paused
none 1 waiting: waiting waiting blocked review ready paused
none 1 needs_you: running waiting blocked review ready paused
none 1 finished: running waiting blocked review ready paused
child 0 working: running running running running running running
child 0 waiting: waiting waiting waiting review ready paused
child 0 needs_you: running waiting blocked review ready paused
child 0 finished: running waiting blocked review ready paused
child 1 working: running running running running running running
child 1 waiting: waiting waiting waiting review ready paused
child 1 needs_you: running waiting blocked review ready paused
child 1 finished: running waiting blocked review ready paused
userhold 0 working: running waiting blocked review ready paused
userhold 0 waiting: waiting waiting waiting review ready paused
userhold 0 needs_you: running waiting blocked review ready paused
userhold 0 finished: running waiting blocked review ready paused
userhold 1 working: running waiting blocked review ready paused
userhold 1 waiting: waiting waiting blocked review ready paused
userhold 1 needs_you: running waiting blocked review ready paused
userhold 1 finished: running waiting blocked review ready paused"""
_CONDITIONS = ("running", "waiting", "blocked", "review", "ready", "paused")
_CAUSES = {
    "none": [],
    "child": [{"kind": "waiting", "reason_key": "delegated_child", "owner_kind": "thread"}],
    "userhold": [{"kind": "blocked", "reason_key": "user_hold", "owner_kind": "user", "placed": True}],
}


def test_a_parent_row_never_infers_a_claim_from_a_rolled_up_working_label():
    """branch_display labels a parent working when any descendant works, whatever the parent's own
    condition, so only a leaf reads 'working over a resting condition' as a held claim."""
    lines = []
    for cause, causes in _CAUSES.items():
        for ask in (False, True):
            for label in ("working", "waiting", "needs_you", "finished"):
                shown = [
                    operator_node_state.shown_condition({
                        "display": {"label_key": label, "tone_key": "x"},
                        "execution": {"condition": condition, "causes": causes},
                        "requires_user_action": ask, "review": None,
                        "branch_progress": {"done": 0, "total": 2},
                    })
                    for condition in _CONDITIONS
                ]
                lines.append(f"{cause} {int(ask)} {label}: {' '.join(shown)}")
    assert "\n".join(lines) == _DEV_PARENT_GRID
