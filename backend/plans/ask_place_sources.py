"""One ask's own source, read by its Activity key: is it still open, which instance, what marker.

A key's prefix names its kind, so each probe reads one source by id, never the composition of
every Activity source. ``plans.ask_place`` calls ``probe`` before its write transaction, and again
inside it before the upsert, so a close that lands between the two refuses the write.

The instance is set only for per-document keys (``review:`` the earliest open hold, ``doc:`` the
oldest unread reply): a row written for an earlier ask on the same document counts as no row.
The marker is what the source already carries for a change (task revision, newest hold, the
decision's or draft's recorded revision, the held reply's version, the fill id, the newest reply).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable

from plans.errors import PlanInputError

KINDS = ("task", "review", "decision", "held-reply", "approval", "draft", "doc")


@dataclass(frozen=True)
class SourceAsk:
    """What one key's source says now. ``open`` False means the ask left Activity."""

    open: bool
    instance: str | None = None
    marker: str | None = None


CLOSED = SourceAsk(False)


def split_key(ask_key: str) -> tuple[str, str]:
    """``(kind, id)`` for an Activity key; refuses one whose prefix names no kind."""
    if ask_key.startswith("approval:fill:"):
        return "approval", ask_key[len("approval:fill:"):]
    kind, _, ident = ask_key.partition(":")
    if kind not in KINDS or not ident:
        raise PlanInputError(f"'{ask_key}' is not an Activity key")
    return kind, ident


def probe(db, user_id: str, ask_key: str) -> SourceAsk:
    """Whether the ask behind a key is still open on the person, read from its own source."""
    kind, ident = split_key(ask_key)
    return _PROBES[kind](db, user_id, ident)


def _task(db, _user_id: str, node_id: str) -> SourceAsk:
    from plans.public import TERMINAL_STATES

    row = db.execute(
        "SELECT n.state, n.archived_at, n.revision, p.state AS plan_state FROM plan_nodes n"
        " JOIN plans p ON p.id=n.plan_id WHERE n.id=?", (node_id,),
    ).fetchone()
    if row is None or row["archived_at"] or row["plan_state"] == "archived" or row["state"] in TERMINAL_STATES:
        return CLOSED
    return SourceAsk(True, None, str(row["revision"]))


def _review(db, _user_id: str, artifact_id: str) -> SourceAsk:
    from plans.public import open_ask_artifacts

    holds = open_ask_artifacts(db, artifact_id)
    if not holds:
        return CLOSED
    return SourceAsk(True, str(holds[0]["hold_id"]), str(holds[-1]["hold_id"]))


def _decision(db, _user_id: str, external_id: str) -> SourceAsk:
    row = db.execute(
        "SELECT metadata FROM artifact_identities WHERE external_id=? AND state='active'", (external_id,),
    ).fetchone()
    if row is None:
        return CLOSED
    try:
        metadata = json.loads(row["metadata"] or "{}")
    except ValueError:
        return CLOSED
    if not isinstance(metadata, dict) or metadata.get("attention_state") != "raised":
        return CLOSED
    return SourceAsk(True, None, str(metadata.get("revision") or metadata.get("raised_at") or ""))


def _held_reply(db, user_id: str, reply_id: str) -> SourceAsk:
    row = db.execute(
        "SELECT version FROM held_replies WHERE id=? AND user_id=? AND state='held'", (reply_id, user_id),
    ).fetchone()
    return CLOSED if row is None else SourceAsk(True, None, str(row["version"] or reply_id))


def _approval(_db, user_id: str, fill_id: str) -> SourceAsk:
    from infra import saved_login_fills

    waiting = any(
        fill["id"] == fill_id and fill["state"] == saved_login_fills.AWAITING_USER
        for fill in saved_login_fills.listed(user_id)
    )
    return SourceAsk(True, None, fill_id) if waiting else CLOSED


def _draft(db, _user_id: str, draft_id: str) -> SourceAsk:
    row = db.execute(
        "SELECT recorded_revision FROM action_drafts WHERE id=? AND state='open'", (draft_id,),
    ).fetchone()
    return CLOSED if row is None else SourceAsk(True, None, str(row["recorded_revision"]))


def _doc(db, user_id: str, artifact_id: str) -> SourceAsk:
    from doceditor.activity_reply_rows import _replies

    replies = _replies(db, user_id, (artifact_id,))
    if not replies:
        return CLOSED
    ids = sorted(replies, key=lambda r: (str(r["created_at"]), str(r["reply_id"])))
    return SourceAsk(True, str(ids[0]["reply_id"]), str(ids[-1]["reply_id"]))


_PROBES: dict[str, Callable[..., SourceAsk]] = {
    "task": _task, "review": _review, "decision": _decision, "held-reply": _held_reply,
    "approval": _approval, "draft": _draft, "doc": _doc,
}
