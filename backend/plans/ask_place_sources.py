"""Asks' own sources, read by their Activity keys: open or not, which instance, what marker, who asks.

A key's prefix names its kind, so a read touches only the kinds its keys name, by id, never the
composition of every Activity source. ``read_asks`` reads any number of keys with one query per
kind (a chunk at a time for documents); ``probe`` is its one-key case. ``plans.ask_place`` probes
before its write transaction, and again inside it before the upsert, so a close that lands between
the two refuses the write.

The instance is set only for per-document keys (``review:`` the earliest open hold, ``doc:`` the
oldest unread reply): a row written for an earlier ask on the same document counts as no row.
The marker is what the source already carries for a change (a task's own words, and for a document's
comment task the newest comment to the person, read or not; newest hold, when the decision was raised,
the draft's recorded revision, the held reply's version, the fill id, the newest reply). A task's or
decision's own revision also moves when it is only reordered, so neither is used; rewriting a decision
raises it again.
The thread is the one the ask's Activity row names as its source, whose project is the ask's scope.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from plans.errors import PlanInputError

KINDS = ("task", "review", "decision", "held-reply", "approval", "draft", "doc")


@dataclass(frozen=True)
class SourceAsk:
    """What one key's source says now. ``open`` False means the ask left Activity."""

    open: bool
    instance: str | None = None
    marker: str | None = None
    thread_id: str | None = None
    node_id: str | None = None  # the plan step a task or decision ask sits on

    @property
    def version(self) -> str | None:
        """A short hash of the marker: it changes whenever the ask does."""
        return None if self.marker is None else hashlib.sha256(self.marker.encode()).hexdigest()[:8]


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
    return read_asks(db, user_id, (ask_key,))[ask_key]


def read_asks(db, user_id: str, ask_keys: Iterable[str]) -> dict[str, SourceAsk]:
    """What each key's source says now, ``CLOSED`` for one that has left Activity."""
    wanted: dict[str, dict[str, str]] = defaultdict(dict)
    for key in ask_keys:
        kind, ident = split_key(key)
        wanted[kind][ident] = key
    found: dict[str, SourceAsk] = {}
    for kind, idents in wanted.items():
        asks = _READS[kind](db, user_id, list(idents))
        found.update({key: asks.get(ident, CLOSED) for ident, key in idents.items()})
    return found


def _tasks(db, user_id: str, node_ids: list[str]) -> dict[str, SourceAsk]:
    from doceditor.person_comment_attention import newest_directed
    from plans.node_states import in_work_sql
    from plans.person_comment_task import comment_tasks
    from plans.public import TERMINAL_STATES

    rows = db.execute(
        "SELECT n.id, n.state, n.title, n.description, n.acceptance_criteria, p.owner_id"
        " FROM plan_nodes n JOIN plans p ON p.id=n.plan_id"
        f" WHERE n.id IN (SELECT value FROM json_each(?)) AND {in_work_sql('n')} AND p.state<>'archived'",
        (json.dumps(node_ids),),
    )
    # One task stands for all of a document's comments, so a new one doesn't change its words.
    documents = comment_tasks(db, node_ids)
    newest = newest_directed(db, set(documents.values()), user_id)
    return {str(row["id"]): SourceAsk(
                True, None, json.dumps([row["title"], row["description"], row["acceptance_criteria"],
                                        newest.get(documents.get(str(row["id"]), ""))]),
                row["owner_id"], str(row["id"]))
            for row in rows if row["state"] not in TERMINAL_STATES}


def _reviews(db, _user_id: str, artifact_ids: list[str]) -> dict[str, SourceAsk]:
    from plans.public import open_asks_sql

    holds: dict[str, list[Any]] = defaultdict(list)
    for row in db.execute(
        open_asks_sql("l.artifact_id, h.id AS hold_id, p.owner_id", by="all")
        + " AND l.artifact_id IN (SELECT value FROM json_each(?)) ORDER BY h.created_at, h.id",
        (json.dumps(artifact_ids),),
    ):
        holds[str(row["artifact_id"])].append(row)
    return {artifact: SourceAsk(True, str(rows[0]["hold_id"]), str(rows[-1]["hold_id"]), rows[-1]["owner_id"])
            for artifact, rows in holds.items()}


def _decisions(db, _user_id: str, decision_ids: list[str]) -> dict[str, SourceAsk]:
    from plans.attention_detail import active_identities
    from plans.decision_projection import DECISION_TYPE

    found = {}
    for row in active_identities(db, "i.external_id, i.metadata",
                                 [("local", DECISION_TYPE, ident) for ident in decision_ids]):
        try:
            metadata = json.loads(row["metadata"] or "{}")
        except ValueError:
            continue
        if not isinstance(metadata, dict) or metadata.get("attention_state") != "raised":
            continue
        body = metadata.get("plan_decision")
        body = body if isinstance(body, dict) else {}
        found[str(row["external_id"])] = SourceAsk(
            True, None, body.get("raised_at"), body.get("thread_id"), body.get("node_id"))
    return found


def _held_replies(db, user_id: str, reply_ids: list[str]) -> dict[str, SourceAsk]:
    from core.thread_identity import root_visible_thread_ids

    rows = db.execute(
        "SELECT id, version, sender_thread_id FROM held_replies WHERE user_id=? AND state='held'"
        " AND id IN (SELECT value FROM json_each(?))", (user_id, json.dumps(reply_ids)),
    ).fetchall()
    # Shown on its sender's nearest visible chat, as ``plans.held_attention.pending`` does.
    roots = root_visible_thread_ids([str(row["sender_thread_id"]) for row in rows], db=db)
    return {str(row["id"]): SourceAsk(True, None, str(row["version"] or row["id"]),
                                      roots.get(str(row["sender_thread_id"])) or row["sender_thread_id"])
            for row in rows}


def _approvals(_db, user_id: str, fill_ids: list[str]) -> dict[str, SourceAsk]:
    from infra.activity_approval_rows import waiting  # Activity's own source for these rows

    return {fill["id"]: SourceAsk(True, None, fill["id"], fill["thread_id"])
            for fill in waiting(user_id) if fill["id"] in fill_ids}


def _drafts(db, _user_id: str, draft_ids: list[str]) -> dict[str, SourceAsk]:
    rows = db.execute(
        "SELECT id, recorded_revision, thread_id FROM action_drafts WHERE state='open'"
        " AND id IN (SELECT value FROM json_each(?))", (json.dumps(draft_ids),),
    )
    return {str(row["id"]): SourceAsk(True, None, str(row["recorded_revision"]), row["thread_id"]) for row in rows}


def _docs(db, user_id: str, artifact_ids: list[str]) -> dict[str, SourceAsk]:
    from doceditor.activity_reply_rows import _replies
    from doceditor.feedback_state import _SCOPE_CHUNK

    replies: dict[str, list[Any]] = defaultdict(list)  # newest first within each document
    for start in range(0, len(artifact_ids), _SCOPE_CHUNK):
        for row in _replies(db, user_id, tuple(artifact_ids[start:start + _SCOPE_CHUNK])):
            replies[str(row["artifact_id"])].append(row)
    return {artifact: SourceAsk(True, str(rows[-1]["reply_id"]), str(rows[0]["reply_id"]), rows[0]["author_thread_id"])
            for artifact, rows in replies.items()}


_READS: dict[str, Callable[[Any, str, list[str]], dict[str, SourceAsk]]] = {
    "task": _tasks, "review": _reviews, "decision": _decisions, "held-reply": _held_replies,
    "approval": _approvals, "draft": _drafts, "doc": _docs,
}
