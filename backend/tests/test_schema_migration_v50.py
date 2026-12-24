"""Schema v50 closes the review tasks decision withdrawals failed before #2589."""

from __future__ import annotations


from contextlib import closing
import json
import pytest

from infra.schema import SCHEMA_VERSION
from plans import closure, decision_lifecycle, dependencies, service
from tests.v041_database import fresh_database, upgraded_v041


def _node(db, plan_id: str, title: str) -> str:
    return service.add_node(
        plan_id, kind="task", title=title, acceptance_criteria=f"{title} done", db=db,
    ).id


def _last_transition(db, node_id: str) -> tuple:
    row = db.execute(
        "SELECT event, new_state, payload_json FROM plan_node_events"
        " WHERE node_id=? AND event='state_transition'"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (node_id,),
    ).fetchone()
    return row[0], row[1], json.loads(row[2])


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 233


def _holding(db, plan_id: str, title: str) -> str:
    """A review task with a dependent's edge on it and an armed watch."""
    from automation import watches

    node_id = _node(db, plan_id, title)
    dependent = _node(db, plan_id, f"After {title}")
    dependencies.add_dependency(dependent, node_id, db=db)
    watches.arm_watch(
        node_id, {"type": "deadline", "value": "2099-01-01T00:00:00+00:00"},
        owner_thread="owner", plan_id=plan_id, plan_node_id=node_id,
        armed_by_actor_id="owner", db=db,
    )
    return node_id


def _held(db, node_id: str) -> tuple[int, int]:
    edges = db.execute(
        "SELECT count(*) FROM plan_node_dependencies"
        " WHERE node_id=? OR depends_on_node_id=?", (node_id, node_id),
    ).fetchone()[0]
    armed = db.execute(
        "SELECT count(*) FROM expected_event_watches"
        " WHERE plan_node_id=? AND status='armed'", (node_id,),
    ).fetchone()[0]
    return edges, armed


@pytest.mark.parametrize("build", [fresh_database, upgraded_v041])
def test_a_withdrawal_releases_the_dependent_and_the_armed_watch(build):
    with closing(build()) as db:
        db.execute(
            "INSERT INTO threads (id,user_id,title,created_at,updated_at)"
            " VALUES ('owner','user','Owner','t','t')"
        )
        plan = service.ensure_plan("thread", "owner", db=db)
        review = _holding(db, plan.id, "Review")
        assert _held(db, review) == (1, 1)

        closure.close_node(
            review, reason=decision_lifecycle.WITHDRAWN, actor_id="agent",
            provenance="tool.plans", db=db,
        )

        assert _held(db, review) == (0, 0)
        assert _last_transition(db, review) == (
            "state_transition", "closed", {"reason": decision_lifecycle.WITHDRAWN},
        )
