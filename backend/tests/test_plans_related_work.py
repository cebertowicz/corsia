"""A task's top-level item is the item it sits under, at any depth."""

from __future__ import annotations

from doc_feedback_helpers import seed_thread
from infra.database import get_db
from plans import related_work, service


def _node(db, plan_id: str, title: str, *, parent_id: str | None = None, kind: str = "task") -> str:
    return service.add_node(
        plan_id, kind=kind, title=title, acceptance_criteria="done", intent=title,
        parent_id=parent_id, actor_id=None, db=db,
    ).id


def test_a_task_s_top_level_item_is_the_item_it_sits_under(isolated_db):
    db = get_db()
    try:
        seed_thread(db, "owner")
        plan = service.ensure_plan("thread", "owner", db=db).id
        item = _node(db, plan, "Item", kind="phase")
        branch = _node(db, plan, "Branch", parent_id=item, kind="phase")
        one = _node(db, plan, "One", parent_id=branch)

        assert related_work.top_level(db, one) == item
        assert related_work.top_level(db, item) == item
        assert related_work.top_level(db, "missing") is None
    finally:
        db.close()
