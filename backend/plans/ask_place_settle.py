"""Each source's settle path calls in here when one of the person's asks leaves Activity.

Each adapter runs in the settle path's own transaction, passes the cause it already knows (how
the ask left, who caused it, and its raise time where the path holds it without a read) and calls
``ask_place.end``, which records the exit and deletes the row. No placement rule runs here.
"""

from __future__ import annotations

from typing import Any, Mapping

from plans import ask_place

#: A review ask's clearance detail -> (how, by).
_REVIEW_ENDED = {
    "withdrawn": ("withdrawn", "agent"), "closed": ("settled_elsewhere", "agent"),
    "replaced": ("settled_elsewhere", "agent"), "retired": ("settled_elsewhere", "platform"),
    "rejected": ("acted", "person"), "revision_requested": ("acted", "person"),
    "answered_internally": ("settled_elsewhere", "agent"),
}
#: The person's attention outcomes; any other outcome is the platform's or an agent's.
_PERSON_OUTCOMES = frozenset({"answer", "acknowledge", "dismiss", "reject_with_reason", "request_revision"})


def hold_cleared(db, hold: Mapping[str, Any], detail: Mapping[str, Any] | None) -> None:
    """A user ask's hold ended: once its document has no open ask left, the review ask exits."""
    if hold["kind"] != "blocked" or hold["owner_kind"] != "user" or not hold["owner_id"]:
        return
    artifact_id = str(hold["owner_id"])
    if ask_place.probe(db, "", f"review:{artifact_id}").open:
        return
    how, by = _review_cause(detail)
    ask_place.end(db, f"review:{artifact_id}", how=how, by=by, raised_at=hold["created_at"])


def _review_cause(detail: Mapping[str, Any] | None) -> tuple[str, str]:
    if not detail:
        return "settled_elsewhere", "platform"
    if detail.get("answered_by") == "user" or "verdict" in detail:
        return "acted", "person"
    return _REVIEW_ENDED.get(str(detail.get("ended")), ("settled_elsewhere", "platform"))


def task_ended(db, node: Mapping[str, Any], new_state: str, actor_id: str | None) -> None:
    """A task assigned to the person reached a terminal state."""
    if node["assignee"] != "user" or node["kind"] != "task":
        return
    from plans.boundary import is_user_audit_id

    if is_user_audit_id(actor_id):
        how, by = "acted", "person"
    elif new_state in ("closed", "failed"):
        how, by = "withdrawn", "agent"
    else:
        how, by = "settled_elsewhere", "agent"
    ask_place.end(db, f"task:{node['id']}", how=how, by=by, raised_at=node["created_at"],
                  agent_later=bool(node["later"]))


def attention_cleared(db, identity: Mapping[str, Any], row: Mapping[str, Any], outcome: str) -> None:
    """A raised decision left Activity. A ``supersede`` is its re-raise in waiting: the row stays."""
    from plans.decision_projection import DECISION_TYPE

    if identity["type"] != DECISION_TYPE or outcome in ("defer", "supersede"):
        return
    import json

    try:
        raised_at = json.loads(row["metadata"] or "{}").get("raised_at")
    except (ValueError, AttributeError):
        raised_at = None
    if outcome in _PERSON_OUTCOMES:
        how, by = "acted", "person"
    elif outcome == "retire":
        how, by = "settled_elsewhere", "platform"
    else:
        how, by = "withdrawn", "agent"
    ask_place.end(db, f"decision:{identity['external_id']}", how=how, by=by, raised_at=raised_at)


def held_reply_settled(db, held_id: str, state: str) -> None:
    """A held reply left the person's list: sent or declined by him, or not sent by the platform."""
    how, by = ("settled_elsewhere", "platform") if state == "not_sent" else ("acted", "person")
    ask_place.end(db, f"held-reply:{held_id}", how=how, by=by)


def draft_settled(db, draft_id: str, after: str, discarded_by: str | None) -> None:
    """An email draft was sent or discarded. Only email drafts are shown in Activity."""
    kind = db.execute("SELECT kind FROM action_drafts WHERE id=?", (draft_id,)).fetchone()
    if kind is None or kind["kind"] != "email":
        return  # an invite or message draft is never in Activity and never placed
    how, by = ("withdrawn", "agent") if after == "discarded" and discarded_by == "agent" else ("acted", "person")
    ask_place.end(db, f"draft:{draft_id}", how=how, by=by)
