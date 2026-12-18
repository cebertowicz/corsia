"""Each source's settle path calls in here when one of the person's asks leaves Activity.

Each adapter runs in the settle path's own transaction, passes the cause it already knows (how
the ask left, who caused it, and its raise time, the one Activity showed) and calls
``ask_place.end``, which records the exit and deletes the row. No placement rule runs here.

A fill approval lives in process memory with no transaction of its own, so ``fill_ended`` opens
one after the in-memory change. A restart drops waiting approvals without any call here; their
rows are left for the orphan count.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping

from plans import ask_place

logger = logging.getLogger(__name__)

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

    try:  # the decision body keeps its raise time (plans.decision_projection)
        raised_at = (json.loads(row["metadata"] or "{}").get("plan_decision") or {}).get("raised_at")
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
    row = db.execute("SELECT created_at FROM held_replies WHERE id=?", (held_id,)).fetchone()
    ask_place.end(db, f"held-reply:{held_id}", how=how, by=by, raised_at=row["created_at"] if row else None)


def draft_settled(db, draft_id: str, after: str, discarded_by: str | None) -> None:
    """An email draft was sent or discarded. Only email drafts are shown in Activity."""
    row = db.execute("SELECT kind, created_at FROM action_drafts WHERE id=?", (draft_id,)).fetchone()
    if row is None or row["kind"] != "email":
        return  # an invite or message draft is never in Activity and never placed
    how, by = ("withdrawn", "agent") if after == "discarded" and discarded_by == "agent" else ("acted", "person")
    ask_place.end(db, f"draft:{draft_id}", how=how, by=by, raised_at=row["created_at"])


def fill_ended(fill_id: str, *, how: str, by: str, raised_at: str | None) -> None:
    """A waiting fill approval left the person: answered, replaced, or its login went away.

    Best effort in its own transaction: a failed exit leaves the row for the orphan count.
    """
    from infra.database import write_transaction

    try:
        with write_transaction(None, scope="ask_place_fill_end") as db:
            ask_place.end(db, f"approval:fill:{fill_id}", how=how, by=by, raised_at=raised_at)
    except Exception:  # noqa: BLE001 -- the person's answer already stands; only the exit record is lost
        logger.exception("ask places: exit not recorded for fill approval %s", fill_id)


def documents_open(db, user_id: str, artifact_ids: tuple[str, ...]) -> dict[str, str]:
    """The listed documents whose Activity row is open now, each with the raise time that row shows."""
    from doceditor.activity_reply_rows import _replies

    if not artifact_ids:
        return {}
    opened: dict[str, str] = {}
    for row in _replies(db, user_id, artifact_ids):  # newest reply first, as the row's raised_at
        opened.setdefault(str(row["artifact_id"]), str(row["created_at"]))
    return opened


def documents_read(db, user_id: str, before: Mapping[str, str]) -> None:
    """After the person's read stamp: each document open before it and closed now exits once."""
    if not before:
        return
    still = documents_open(db, user_id, tuple(before))
    for artifact_id, raised_at in before.items():
        if artifact_id not in still:
            ask_place.end(db, f"doc:{artifact_id}", how="acted", by="person", raised_at=raised_at)
