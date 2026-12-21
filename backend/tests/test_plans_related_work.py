"""Related work is the same top-level item, a dependency between the branches, or the page's owner."""

from __future__ import annotations

from doc_feedback_helpers import add_comment, batches, feedback_nodes, seed_document, seed_thread
from doceditor import feedback_batches
from infra.database import get_db
from plans import related_work, service


def _node(db, plan_id: str, title: str, *, parent_id: str | None = None, kind: str = "task") -> str:
    return service.add_node(
        plan_id, kind=kind, title=title, acceptance_criteria="done", intent=title,
        parent_id=parent_id, actor_id=None, db=db,
    ).id


def _depends(db, node_id: str, on: str) -> None:
    db.execute(
        "INSERT INTO plan_node_dependencies(node_id,depends_on_node_id,created_at) VALUES (?,?,?)",
        (node_id, on, "2026-12-11T00:00:00+00:00"),
    )
    db.commit()


def _plan(db, thread_id: str = "owner") -> str:
    seed_thread(db, thread_id)
    return service.ensure_plan("thread", thread_id, db=db).id


def test_tasks_under_one_top_level_item_are_related(isolated_db):
    db = get_db()
    try:
        plan = _plan(db)
        item = _node(db, plan, "Item", kind="phase")
        branch = _node(db, plan, "Branch", parent_id=item, kind="phase")
        one = _node(db, plan, "One", parent_id=branch)
        two = _node(db, plan, "Two", parent_id=item)

        assert related_work.related(db, one, two) and related_work.related(db, two, one)
        assert related_work.top_level(db, one) == item
    finally:
        db.close()


def test_an_archived_item_relates_nothing_under_it_and_an_edge_to_it_relates_nothing(isolated_db):
    """Each branch stops below an archived ancestor, as the plan's own aggregates do."""
    db = get_db()
    try:
        plan = _plan(db)
        item = _node(db, plan, "Item", kind="phase")
        one = _node(db, plan, "One", parent_id=_node(db, plan, "Left", parent_id=item, kind="phase"))
        two = _node(db, plan, "Two", parent_id=_node(db, plan, "Right", parent_id=item, kind="phase"))
        other = _node(db, plan, "Other", parent_id=_node(db, plan, "Elsewhere", kind="phase"))
        assert related_work.related(db, one, two)

        from tests.plan_writer_authorizer import raw_plan_seed

        with raw_plan_seed(db):
            db.execute("UPDATE plan_nodes SET archived_at='2026-12-12T00:00:00+00:00' WHERE id=?", (item,))
        db.commit()
        _depends(db, other, item)

        assert not related_work.related(db, one, two) and not related_work.related(db, two, one)
        assert not related_work.related(db, one, other)
    finally:
        db.close()


def test_different_top_level_items_without_an_edge_are_unrelated(isolated_db):
    db = get_db()
    try:
        plan = _plan(db)
        one = _node(db, plan, "One", parent_id=_node(db, plan, "A", kind="phase"))
        two = _node(db, plan, "Two", parent_id=_node(db, plan, "B", kind="phase"))

        assert not related_work.related(db, one, two)
    finally:
        db.close()


def test_a_dependency_on_an_ancestor_relates_the_branches_both_ways(isolated_db):
    """An edge between any node on one task's chain and any node on the other's."""
    db = get_db()
    try:
        plan = _plan(db)
        branch_a = _node(db, plan, "A", kind="phase")
        branch_b = _node(db, plan, "B", kind="phase")
        one = _node(db, plan, "One", parent_id=branch_a)
        two = _node(db, plan, "Two", parent_id=branch_b)
        _depends(db, one, branch_b)

        assert related_work.related(db, one, two) and related_work.related(db, two, one)
    finally:
        db.close()


def test_a_task_in_another_plan_is_unrelated(isolated_db):
    db = get_db()
    try:
        one = _node(db, _plan(db, "owner"), "One")
        two = _node(db, _plan(db, "other"), "Two")

        assert not related_work.related(db, one, two)
        assert not related_work.related(db, one, "missing")
    finally:
        db.close()


def test_one_big_top_level_item_makes_everything_related(isolated_db):
    """The page's accepted edge: a plan kept as one item hears its pages live."""
    db = get_db()
    try:
        plan = _plan(db)
        item = _node(db, plan, "Everything", kind="phase")
        one = _node(db, plan, "One", parent_id=_node(db, plan, "A", parent_id=item, kind="phase"))
        two = _node(db, plan, "Two", parent_id=_node(db, plan, "B", parent_id=item, kind="phase"))

        assert related_work.related(db, one, two)
    finally:
        db.close()


def test_the_page_owner_counts_as_related_to_its_page_task(isolated_db):
    """The page's task sits beside its owner, yet working the owner is related work."""
    db = get_db()
    try:
        plan = _plan(db)
        seed_thread(db, "author", title="Reviewer")
        writing = _node(db, plan, "Write the page")
        elsewhere = _node(db, plan, "Something else")
        artifact_id = seed_document(db, "owner")
        db.execute(
            "UPDATE artifact_registrations SET origin_plan_node_id=? WHERE artifact_id=? AND retired_at IS NULL",
            (writing, artifact_id),
        )
        db.commit()
        add_comment(db, artifact_id)
        feedback_batches.close_batch(db, batches(db, state="open")[0]["id"], "quiet")
        (page,) = feedback_nodes(db, "owner")

        assert not related_work.related(db, writing, page["id"])
        assert related_work.to_page_task(db, writing, page["id"])
        assert related_work.to_page_task(db, page["id"], page["id"])
        assert not related_work.to_page_task(db, elsewhere, page["id"])
    finally:
        db.close()
