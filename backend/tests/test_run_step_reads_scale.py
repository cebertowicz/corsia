"""Reading a run's own steps costs that run, not the plan history around it.

Three reads run inside a write that settles a step: whether the reviewer has seen the work
(``fresh_reviewer.has_seen_the_work``), a run's step list as it ends (``run_end._steps``) and the
offers a correction voids (``gate_handoff.after_correction``). Each once found a run's children by
``parent_id`` alone, which no index serves, so each scanned every node of every plan while the
write lock was held. Measured like ``test_gate_handoff_scale``: SQLite VM steps, flat between a
database with no settled history and one with ``N`` (``CORSIA_PLAN_SCALE_SIZES``).
"""

from __future__ import annotations

import pytest

from plans import fresh_reviewer, gate_handoff, node_creation, run_end, service, workflow_fields
from tests.plan_scale_fixture import build
from tests.test_plan_open_tree_scale import SAMPLE_EVERY, SIZES, STEP_TOLERANCE, measure

STEPS = [
    {"id": "build", "check": "Done", "difficulty": "routine"},
    {"id": "gate", "gate": "acceptance", "check": "Approved", "difficulty": "routine"},
    {"id": "review", "by": "reviewer", "required": True, "difficulty": "routine"},
]
READS = ("has_seen_the_work", "run_end._steps", "gate_handoff.after_correction")


def _calls(scale) -> dict:
    db = scale.db
    phase = node_creation.create_node(
        db, scale.plan_id, kind="phase", title="Run", acceptance_criteria="done", parent_id=None,
        order_key=None, description=None, workflow_ref="reviewed", workflow_version="v1", workflow_step=None,
        difficulty="routine", size="unknown", checkpoint_exception=False, assignee=None, spawn_kind=None,
        watchdog_budget_seconds=None, follow_up_of=None, actor_id=None, provenance="t", node_id=service._id(),
    )
    built, _gate, review = (
        entry["id"] for entry in workflow_fields.build_run(db, phase, STEPS, causing_executor=None)
    )
    phase_row, review_row = service._node_row(db, phase.id), service._node_row(db, review)
    return {
        "has_seen_the_work": lambda: fresh_reviewer.has_seen_the_work(db, review_row, "w2"),
        "run_end._steps": lambda: run_end._steps(db, phase_row),
        "gate_handoff.after_correction": lambda: gate_handoff.after_correction(db, built),
    }


@pytest.fixture(scope="module")
def measured():
    found: dict[str, dict[int, int]] = {}
    for size in SIZES:
        scale = build(size)
        for name, call in _calls(scale).items():
            call()  # primes statement caches
            steps, result = measure(scale.db, call)
            found.setdefault(name, {})[size] = steps
            if name == "has_seen_the_work":
                assert result is False
            if name == "run_end._steps":
                assert [step["step"] for step in result[0]] == ["build", "gate", "review"]
        scale.db.close()
    return found


@pytest.mark.parametrize("read", READS)
def test_a_runs_step_read_is_flat_in_settled_history(measured, read: str) -> None:
    sizes = measured[read]
    small, large = min(sizes), max(sizes)
    print(f"\n{read}: " + ", ".join(f"{size}: {steps} steps" for size, steps in sorted(sizes.items())))
    assert sizes[large] <= sizes[small] * STEP_TOLERANCE + 2 * SAMPLE_EVERY, (read, sizes)
