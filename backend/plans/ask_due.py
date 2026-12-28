"""The asker's ``due`` and ``clear_due`` on the raise tools, and the line their results end with.

``take`` runs before a plan mutation is dispatched, inside its write: it lifts ``due`` and
``clear_due`` out of the parameters and refuses them on an operation that puts no ask on the
person. ``placed`` runs after the dispatch, in the same write: it stores the asker's side through
``plans.ask_place`` and adds the placement line to the result. The tool texts live here so each
raise tool shows the same words.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from plans import ask_place
from plans.ask_place_events import Source
from plans.errors import PlanInputError

FIELDS = ("due", "clear_due")

_DUE = (
    "Optional. The day (YYYY-MM-DD, the person's time zone) the person needs to act on this, only when "
    "they or someone outside set a date (a filing deadline, a date they gave you); never your own target. "
    "If acting takes more than a day, give the day to start and put the deadline itself in the ask's text. "
    "Until that day the ask waits in the person's Later (unless they placed it themselves); from it, it's in "
    "Today, then overdue. Omit it for Today now. "
)
PLAN_APPLIES = (
    "It applies only when you put an ask on the person: add or insert with assignee user, edit of a task "
    "assigned to them, or block_node with owner_kind user."
)
DUE_PLAN_UPDATE = _DUE + PLAN_APPLIES + (
    " When you edit that task or block again on the same document, leaving due out keeps the earlier date."
)
DUE_DECISION = _DUE + (
    "It applies on draft or update; it takes effect when you raise the decision. "
    "Updating a raised decision without due keeps the earlier date."
)
DUE_DRAFT = _DUE + "When you replace a draft (draft_id), leaving due out keeps the earlier date."
_CLEAR_TAIL = "no longer applies; the ask then goes to Today unless the person placed it."
CLEAR_PLAN_UPDATE = (
    "Optional. Set true only when you edit a task assigned to the person, or block again on the same "
    "document, and the deadline you gave earlier " + _CLEAR_TAIL
)
CLEAR_DECISION = (
    "Optional. Set true only when you update a raised decision and the deadline you gave earlier " + _CLEAR_TAIL
)
CLEAR_DRAFT = (
    "Optional. Set true only when you replace a draft (draft_id) and the date you gave earlier " + _CLEAR_TAIL
)


def schemas(due: str, clear: str) -> dict[str, dict[str, Any]]:
    """The two parameters as a tool schema shows them."""
    return {
        "due": {"type": "string", "format": "date", "description": due},
        "clear_due": {"type": "boolean", "description": clear},
    }


@dataclass(frozen=True)
class Asked:
    """A raise's asker side: the day given, or a clear, or neither (keep)."""

    due: str | None
    clear: bool
    only: bool = False  # an edit that names nothing but the date


def lift(params: dict[str, Any]) -> Asked:
    """Take ``due``/``clear_due`` out of ``params`` and check their form."""
    due, clear = params.pop("due", None), params.pop("clear_due", None)
    if clear not in (None, True, False):
        raise PlanInputError("`clear_due` must be true or false.")
    if due is not None and clear:
        raise PlanInputError("Pass either `due` or `clear_due`, not both.")
    return Asked(ask_place.valid_date(due, "due") if due is not None else None, bool(clear))


def take(db, operation: str, params: dict[str, Any], actor) -> Asked | None:
    """Before dispatch: the asked side when this operation puts an ask on the person, else None."""
    given = [field for field in FIELDS if field in params]
    asked = lift(params) if given else Asked(None, False)
    if actor.kind != "thread" or not _raises(db, operation, params):
        if given:
            raise PlanInputError(f"`{given[0]}` doesn't apply here. {PLAN_APPLIES}")
        return None
    if operation == "edit" and set(params) <= {"node_id", "expected_revision"}:
        return Asked(asked.due, asked.clear, only=True)
    return asked


def _raises(db, operation: str, params: dict[str, Any]) -> bool:
    if operation in ("add", "insert"):
        return params.get("assignee") == "user"
    if operation == "block_node":
        return params.get("owner_kind") == "user"
    if operation == "edit" and isinstance(params.get("node_id"), str):
        row = db.execute("SELECT assignee FROM plan_nodes WHERE id=?", (params["node_id"],)).fetchone()
        return row is not None and row["assignee"] == "user"
    return False


def placed(db, plan_id: str, operation: str, params: dict[str, Any], result: Any, asked: Asked | None,
           *, reader: str | None) -> Any:
    """After dispatch, in the same write: store the asker's side and end the result with its line."""
    if asked is None:
        return result
    if not isinstance(result, dict):
        from plans.boundary import node_projection

        result = {"node": node_projection(result)}
    key = _key(db, operation, params, result)
    user_id = ask_place.person_for_plan(db, plan_id)
    if key is None or user_id is None:
        return result
    owner = db.execute("SELECT owner_kind, owner_id FROM plans WHERE id=?", (plan_id,)).fetchone()
    result["placement"] = ask_place.asker_due(
        db, user_id, key, due=asked.due, clear_due=asked.clear, asker_id=owner["owner_id"] if owner else None,
        source=_source(owner), reader=reader,
    )
    return result


def _source(plan: Any) -> Source:
    """The plan's owner, as the placement event's agent or project."""
    if not plan:
        return Source()
    kind, owner = plan["owner_kind"], plan["owner_id"] or None
    return Source(agent_thread_id=owner if kind == "thread" else None,
                  project_id=owner if kind == "project_scope" else None)


def _key(db, operation: str, params: dict[str, Any], result: dict[str, Any]) -> str | None:
    node = result.get("node")
    node_id = params.get("node_id") or (node.get("id") if isinstance(node, dict) else None)
    if not node_id:
        return None
    if operation != "block_node":
        return f"task:{node_id}"
    hold = db.execute(
        "SELECT owner_id FROM plan_node_holds WHERE node_id=? AND kind='blocked' AND owner_kind='user'"
        " AND cleared_at IS NULL ORDER BY created_at DESC LIMIT 1", (node_id,),
    ).fetchone()
    return f"review:{hold['owner_id']}" if hold and hold["owner_id"] else None


#: The decision's metadata key holding a date (or clear) given before it is raised.
_PENDING = "ask_due_pending"


def on_decision(db, plan: dict, result: dict, asked: Asked | None, *, reader: str | None) -> dict:
    """``plan_decision``. A date given while the decision isn't raised is kept with the decision
    (its identity metadata, beside its body) and written to ``ask_places`` only at the raise, so a
    decision never raised leaves no row. On a raised decision a date takes effect at once. Each
    result says where the ask sits once raised (or now, on the raise)."""
    if asked is not None and asked.due is None and not asked.clear:
        return result
    decision = result["decision"]
    user_id = ask_place.person_for_plan(db, plan["id"])
    if asked is not None and decision["state"] != "raised":
        _keep(db, decision["id"], {"due": asked.due} if asked.due is not None else {"clear": True})
        if user_id is not None:
            result["placement"] = ask_place.preview_due(
                db, user_id, f"decision:{decision['id']}", due=asked.due, clear_due=asked.clear, reader=reader,
            )
        return result
    if asked is None:  # the raise: the kept date, if any, takes effect now
        kept = _kept(db, decision["id"])
        if kept is not None:
            _keep(db, decision["id"], None)
        asked = Asked(kept.get("due"), bool(kept.get("clear"))) if kept else Asked(None, False)
    if user_id is None:
        return result
    result["placement"] = ask_place.asker_due(
        db, user_id, f"decision:{decision['id']}", due=asked.due, clear_due=asked.clear,
        asker_id=plan["owner_id"], source=_source(plan), reader=reader,
    )
    return result


def _keep(db, decision_id: str, value: dict | None) -> None:
    from plans.decision_projection import DECISION_TYPE
    from registry import models

    models.update_metadata("local", DECISION_TYPE, decision_id, {_PENDING: value}, db=db)


def _kept(db, decision_id: str) -> dict | None:
    import json

    from plans.decision_projection import identity_row

    row = identity_row(db, decision_id)
    try:
        kept = json.loads(row["metadata"] or "{}").get(_PENDING) if row is not None else None
    except (TypeError, ValueError, AttributeError):
        return None
    return kept if isinstance(kept, dict) else None
