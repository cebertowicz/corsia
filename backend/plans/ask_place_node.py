"""The Activity ask a plan row stands for, and where it sits: read when that row's menu opens.

A plan row's menu offers the same set-aside choices as the ask's own row in Activity, so it needs
the ask's key (only the server names one) and its place (Back to Today shows only when it is in
Later). The plan read can't carry them: a move changes no plan revision, so its 304 would keep a
stale place. Reads only; the move itself is ``POST /api/attention/places``.

Each kind is found by the predicate Activity lists it by, on this one plan, and placed by
Activity's own ``ask_place_read.annotate``, so the menu and the Activity row can't disagree.
Like Activity's list, it keeps an ask whose agent set its own task aside (``later_asks``).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from plans import activity_projection, activity_rows, ask_place, decision_projection, operator_display_state, person_comment_task, user_ask
from plans.ask_place_lead import project_of
from plans.ask_place_read import annotate
from plans.ask_place_sources import probe
from plans.boundary import PlanActor

_NOTHING: dict[str, Any] = {"ask": None, "node_revision": None}


def for_node(db, user_id: str, node_id: str) -> dict[str, Any]:
    """``ask`` (key, place, place_reason) or None when the row is no ask in this person's Activity.

    ``node_revision`` is for Won't do on a question's Activity row, which knows its plan row but not its revision.

    A row that is missing, finished, in a paused plan or not this person's answers the same None,
    so the read says nothing about a plan they can't see.
    """
    now = datetime.now(timezone.utc)
    clock = {"server_now": now.isoformat(), "time_zone": ask_place.stored_zone(db, user_id)}
    plan = db.execute(
        "SELECT p.*, n.revision AS node_revision FROM plan_nodes n JOIN plans p ON p.id=n.plan_id WHERE n.id=?",
        (node_id,),
    ).fetchone()
    actor = PlanActor(None, user_id, None, kind="user")
    if plan is None or not activity_projection.counted_plan_ids([plan["id"]], actor=actor, db=db):
        return {**_NOTHING, **clock}
    row = _decision(db, plan["id"], node_id) or _review(db, node_id) or _task(db, user_id, dict(plan), node_id)
    if row is None:
        return {**_NOTHING, **clock}
    row["source"] = {"project_id": project_of(db, probe(db, user_id, row["key"]))}  # whose lead speaks for it
    annotate(db, user_id, [row], now=now)
    return {
        "ask": {field: row[field] for field in ("key", "place", "place_reason")},
        "node_revision": plan["node_revision"], **clock,
    }


def _decision(db, plan_id: str, node_id: str) -> dict[str, Any] | None:
    fact = next((item for item in decision_projection.activity_facts([plan_id], db=db)
                 if item["node_id"] == node_id and item["answerable"] and not item["node_paused"]), None)
    if fact is None:
        return None
    identity = db.execute("SELECT external_id FROM artifact_identities WHERE id=?", (fact["artifact_id"],)).fetchone()
    return {"kind": "decision", "key": f"decision:{identity['external_id']}", "detail": {"node_id": node_id}}


def _review(db, node_id: str) -> dict[str, Any] | None:
    """The document this row asks the person to review; the newest, should it ask on several."""
    ask = db.execute(
        user_ask.open_asks_sql("l.artifact_id", by="node")
        + " AND NOT " + operator_display_state.ask_deferred_sql("n.id", plan_state_sql="p.state", later_asks=True)
        + " ORDER BY h.created_at DESC, h.id DESC LIMIT 1", (node_id,),
    ).fetchone()
    if ask is None:
        return None
    return {"kind": "review", "key": f"review:{ask['artifact_id']}", "detail": {"artifact_id": ask["artifact_id"]}}


def _task(db, user_id: str, plan: dict[str, Any], node_id: str) -> dict[str, Any] | None:
    # A document's comment task has no row in Your tasks while its replies show in Notifications, and telling
    # which needs Activity's whole reply read, so its plan row offers no set aside.
    if person_comment_task.comment_tasks(db, [node_id]) or not activity_rows.person_task_plans(db, user_id, plan["id"]):
        return None
    if not any(node["id"] == node_id for node in activity_rows._due_person_tasks(db, {plan["id"]: plan}, True)):
        return None
    return {"kind": "task", "key": f"task:{node_id}", "detail": {"node_id": node_id}}
