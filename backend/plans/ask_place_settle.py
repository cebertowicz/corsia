"""Each source's settle path calls in here when one of the person's asks leaves Activity.

Each adapter runs in the settle path's own transaction, passes the cause it already knows (how
the ask left, who caused it, and its raise time, the one Activity showed) and calls
``ask_place.end``, which records the exit and deletes the row. No placement rule runs here.

A per-document ask holds while its document keeps anything open: when the oldest open item goes
and others stay (one review answered among several, a partial read), the path calls
``ask_place.carry`` instead, and the row follows the new oldest item.

A fill approval lives in process memory with no transaction of its own, so ``fill_ended`` opens
one after the in-memory change. A restart drops waiting approvals without any call here; their
rows are left for the orphan count.

The asking agent (``agent_thread_id``) rides the exit where the path's own read already has it;
``task_ended`` has no agent, and no exit path has the project, without another read.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Mapping

from plans import ask_place
from plans.ask_place_events import Source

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
    key = f"review:{hold['owner_id']}"
    from plans.boundary import is_user_audit_id

    asker = str(hold["created_by_actor_id"] or "")  # an audit id: a thread's, the person's, or "system"
    source = Source(agent_thread_id=None if asker in ("", "system") or is_user_audit_id(asker) else asker)
    still = ask_place.probe(db, "", key)
    if still.open:  # another review on the document stays open: the ask holds on the oldest
        ask_place.carry(db, key, run=(str(hold["id"]),), instance=str(still.instance), source=source)
        return
    how, by = _review_cause(detail)
    ask_place.end(db, key, how=how, by=by, raised_at=hold["created_at"], instance=str(hold["id"]), source=source)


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
    try:  # the decision body keeps its raise time and asking thread (plans.decision_projection)
        body = json.loads(row["metadata"] or "{}").get("plan_decision") or {}
        raised_at, asker = body.get("raised_at"), body.get("thread_id")
    except (ValueError, AttributeError):
        raised_at = asker = None
    if outcome in _PERSON_OUTCOMES:
        how, by = "acted", "person"
    elif outcome == "retire":
        how, by = "settled_elsewhere", "platform"
    else:
        how, by = "withdrawn", "agent"
    ask_place.end(db, f"decision:{identity['external_id']}", how=how, by=by, raised_at=raised_at,
                  source=Source(agent_thread_id=asker if isinstance(asker, str) and asker else None))


def held_reply_settled(db, held_id: str, state: str) -> None:
    """A held reply left the person's list: sent or declined by him, or not sent by the platform."""
    how, by = ("settled_elsewhere", "platform") if state == "not_sent" else ("acted", "person")
    row = db.execute("SELECT created_at, user_id, sender_thread_id FROM held_replies WHERE id=?", (held_id,)).fetchone()
    ask_place.end(db, f"held-reply:{held_id}", how=how, by=by, raised_at=row["created_at"] if row else None,
                  user_id=row["user_id"] if row else None,
                  source=Source(agent_thread_id=row["sender_thread_id"] if row else None))


def draft_settled(db, draft_id: str, after: str, discarded_by: str | None) -> None:
    """An email draft was sent or discarded. Only email drafts are shown in Activity."""
    row = db.execute("SELECT kind, created_at, thread_id FROM action_drafts WHERE id=?", (draft_id,)).fetchone()
    if row is None or row["kind"] != "email":
        return  # an invite or message draft is never in Activity and never placed
    how, by = ("withdrawn", "agent") if after == "discarded" and discarded_by == "agent" else ("acted", "person")
    ask_place.end(db, f"draft:{draft_id}", how=how, by=by, raised_at=row["created_at"],
                  source=Source(agent_thread_id=row["thread_id"]))


def fill_ended(approval: Any, *, how: str, by: str) -> None:
    """A waiting fill approval (``id``, ``created_at``, ``user_id``, ``thread_id``) left the person:
    answered, replaced, or its login went away.

    Best effort in its own transaction: a failed exit leaves the row for the orphan count.
    """
    from infra.database import write_transaction

    try:
        with write_transaction(None, scope="ask_place_fill_end") as db:
            ask_place.end(db, f"approval:fill:{approval.id}", how=how, by=by, raised_at=approval.created_at,
                          user_id=approval.user_id, source=Source(agent_thread_id=approval.thread_id))
    except Exception:  # noqa: BLE001 -- the person's answer already stands; only the exit record is lost
        logger.exception("ask places: exit not recorded for fill approval %s", approval.id)


@dataclass(frozen=True)
class OpenDocument:
    """One document's qualifying unread replies, oldest first, as (created_at, reply_id, root_id)."""

    replies: tuple[tuple[str, str, str], ...]
    #: The newest reply's author, the agent the Activity row names.
    agent_thread_id: str | None

    @property
    def instance(self) -> str:
        return self.replies[0][1]

    @property
    def raised_at(self) -> str:
        return self.replies[-1][0]


@dataclass(frozen=True)
class Before:
    """The documents open before a read, and the comment state that read saw."""

    user_id: str
    artifact_ids: tuple[str, ...]
    mark: tuple[Any, ...]
    documents: Mapping[str, OpenDocument]


def _comments_mark(db, artifact_ids: tuple[str, ...]) -> tuple[Any, ...]:
    """The listed documents' comment count and newest rowid, off ``idx_doc_comments_artifact``."""
    row = db.execute("SELECT COUNT(*), MAX(rowid) FROM doc_comments WHERE artifact_id IN (SELECT value FROM json_each(?))",
                     (json.dumps(artifact_ids),)).fetchall()[0]  # drained: no read left open before BEGIN
    return (row[0], row[1])


def documents_open(db, user_id: str, artifact_ids: tuple[str, ...]) -> dict[str, OpenDocument]:
    """The listed documents whose Activity row is open now, with their qualifying unread replies."""
    from doceditor.activity_reply_rows import _replies

    grouped: dict[str, list[tuple[str, str, str]]] = {}
    agents: dict[str, str] = {}
    for row in _replies(db, user_id, artifact_ids) if artifact_ids else ():  # newest reply first
        artifact_id = str(row["artifact_id"])
        agents.setdefault(artifact_id, str(row["author_thread_id"] or ""))
        grouped.setdefault(artifact_id, []).append((str(row["created_at"]), str(row["reply_id"]), str(row["root_id"])))
    return {artifact_id: OpenDocument(tuple(sorted(replies)), agents[artifact_id] or None)
            for artifact_id, replies in grouped.items()}


def documents_before(db, user_id: str, artifact_ids: tuple[str, ...]) -> Before:
    """Before the read's write transaction, on its clean connection: what is open, and the state seen.

    The mark is read first, so a comment written before the documents are read changes it too.
    """
    mark = _comments_mark(db, artifact_ids)
    return Before(user_id, artifact_ids, mark, documents_open(db, user_id, artifact_ids))


def documents_confirm(db, before: Before) -> Mapping[str, OpenDocument]:
    """First thing inside the lock: the documents open now, read again only if a comment changed.

    A comment written, deleted or added between the two reads changes the mark, and the open set is
    read again under the lock. Not covered: a change that alters which replies qualify without
    touching a comment (an owner's registration released, a thread moved to another person); that
    read is then off by that change until the next read of the document. Also not covered: the mark
    is COUNT plus MAX(rowid), and ``doc_comments``' implicit rowid can be reused, so deleting the
    newest comment and inserting one between the reads leaves the mark unchanged. The result still
    equals a serialized run, because a new reply starts a new instance.
    """
    if _comments_mark(db, before.artifact_ids) == before.mark:
        return before.documents
    return documents_open(db, before.user_id, before.artifact_ids)


def _stamps(db, user_id: str, roots: set[str]) -> dict[str, tuple[str, str]]:
    """Each thread's read stamp (seen_at, seen_reply_id), one keyed lookup a thread; none: never read."""
    return {str(row["root_id"]): (str(row["seen_at"] or ""), str(row["seen_reply_id"] or "")) for row in db.execute(
        "SELECT root_id, seen_at, seen_reply_id FROM doc_comment_thread_views"
        " WHERE user_id=? AND root_id IN (SELECT value FROM json_each(?))", (user_id, json.dumps(sorted(roots))))}


def documents_read(db, user_id: str, before: Mapping[str, OpenDocument]) -> None:
    """After the person's read stamp: a document still open holds its ask; one closed exits once.

    Only read stamps moved, so which of ``before``'s replies stay unread is each thread's own stamp,
    not the whole unread query again: first only each document's oldest reply (still unread, the
    document is open on the same instance), then every thread of the documents where it was read.
    One with some left stays open, its row carried to the oldest still unread, in this transaction,
    so a partial read never shows the document back in Today. The exits are written after commit,
    in their own transaction (``documents_left``), off this lock.
    """
    if not before:
        return
    oldest = _stamps(db, user_id, {document.replies[0][2] for document in before.values()})
    moved = {artifact_id: document for artifact_id, document in before.items()
             if document.replies[0][:2] <= oldest.get(document.replies[0][2], ("", ""))}
    if not moved:
        return
    stamps = _stamps(db, user_id, {root for document in moved.values() for _, _, root in document.replies})
    closed: list[tuple[str, OpenDocument]] = []
    for artifact_id, document in moved.items():
        unread = [reply for reply in document.replies if reply[:2] > stamps.get(reply[2], ("", ""))]
        if not unread:
            closed.append((artifact_id, document))
            continue
        ask_place.carry(db, f"doc:{artifact_id}", run=_run(document), instance=unread[0][1], user_id=user_id,
                        source=Source(agent_thread_id=document.agent_thread_id))
    if closed:
        from infra.write_effects import after_commit

        after_commit(db, lambda: documents_left(db, user_id, closed))


def _run(document: OpenDocument) -> tuple[str, ...]:
    return tuple(reply_id for _, reply_id, _ in document.replies)


def documents_left(db, user_id: str, closed: list[tuple[str, OpenDocument]]) -> None:
    """After the read committed: one exit per closed document, in one small transaction of its own.

    Best effort: the read already stands, so a failed write is logged and dropped, never raised.
    Lost then: only those exit events. Their rows stay, harmless: a new reply starts a new instance,
    which counts such a row as none, and the next exit of that document deletes it.
    """
    from infra.database import write_transaction

    try:
        with write_transaction(db, scope="ask_place_doc_exits") as connection:
            zone = ask_place.stored_zone(connection, user_id)
            for artifact_id, document in closed:
                ask_place.end(connection, f"doc:{artifact_id}", how="acted", by="person",
                              raised_at=document.raised_at, instance=document.instance, run=_run(document),
                              user_id=user_id, time_zone=zone,
                              source=Source(agent_thread_id=document.agent_thread_id))
    except Exception:  # noqa: BLE001 -- the person's read already committed; only the exit records are lost
        logger.exception("ask places: %d document exits not recorded", len(closed))
