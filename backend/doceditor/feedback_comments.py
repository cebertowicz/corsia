"""Comment-specific helpers used by the canonical feedback batch writer."""

from __future__ import annotations

from typing import Any

from doceditor import comment_acks
from doceditor.feedback_state import USER_AUTHOR_ID
from doceditor.note_names import document_name
from events.envelope import normalize
from registry import models as registry_models
from registry import exemption_restore
from registry.document_supervisor import comment_recipients
from infra import config


def author_id(comment: dict[str, Any]) -> str:
    """Return the stable batch-author principal for one comment."""
    return (
        str(comment["author_thread_id"])
        if comment["author_kind"] == "agent"
        else USER_AUTHOR_ID
    )


def _root_comment(db, comment: dict[str, Any]) -> dict[str, Any] | None:
    """Return a reply's stored top-level parent."""
    parent_id = comment.get("parent_id")
    if not parent_id:
        return None
    row = db.execute("SELECT * FROM doc_comments WHERE id=?", (parent_id,)).fetchone()
    return dict(row) if row else None


def _recipient_for_author(comment: dict[str, Any]) -> str:
    return (
        str(comment["author_thread_id"])
        if comment["author_kind"] == "agent"
        else USER_AUTHOR_ID
    )


def _agent_authors(db, root_id: str) -> set[str]:
    return {str(row["author_thread_id"]) for row in db.execute(
        """SELECT DISTINCT author_thread_id FROM doc_comments
           WHERE (id=? OR parent_id=?) AND author_kind='agent'
             AND author_thread_id IS NOT NULL""", (root_id, root_id),
    )}


def _tagged_agents(db, root_id: str) -> set[str]:
    return {str(row["agent_id"]) for row in db.execute(
        """SELECT DISTINCT t.agent_id FROM doc_comment_tags t JOIN doc_comments c ON c.id=t.comment_id
           WHERE c.id=? OR c.parent_id=?""", (root_id, root_id),
    )}


def _left_agents(db, root_id: str) -> set[str]:
    return {str(row["agent_id"]) for row in db.execute(
        "SELECT agent_id FROM doc_comment_recipient_state WHERE root_id=? AND left_thread=1", (root_id,),
    )}


def participants(db, root_id: str) -> set[str]:
    """Everyone who commented on or is tagged into a thread, who must acknowledge it before it resolves.

    The person counts by commenting or by an agent's tag of them; an agent by commenting or by any
    tag, delivered or not, so the thread cannot resolve before a tagged agent has had its say. An
    agent that left the thread is no longer in it, until a tag brings it back.
    """
    rows = db.execute(
        "SELECT author_kind,tagged_user_id FROM doc_comments WHERE id=? OR parent_id=?", (root_id, root_id),
    ).fetchall()
    people = {USER_AUTHOR_ID} if any(row["author_kind"] == "user" or row["tagged_user_id"] for row in rows) else set()
    agents = (_agent_authors(db, root_id) | _tagged_agents(db, root_id)) - _left_agents(db, root_id)
    return people | agents


def agreed(db, root_id: str) -> bool:
    """Everyone in the thread has acknowledged it."""
    people = participants(db, root_id)
    return bool(people) and people <= comment_acks.acknowledgers(db, root_id)


def _ask_raised_to_person(db, comment: dict[str, Any]) -> bool:
    """Whether an open ask raised to the agent's person carries this document's comments to them."""
    from plans.public import covering_asks

    row = db.execute("SELECT user_id FROM threads WHERE id=?", (comment.get("author_thread_id"),)).fetchone()
    artifact_id = str(comment["artifact_id"])
    return bool(row and row["user_id"] and covering_asks(db, [artifact_id], str(row["user_id"]))[artifact_id])


def artifact_recipients(db, artifact: dict[str, Any] | None) -> tuple[str, ...]:
    """Who receives every comment on a document; with no one, ``("",)`` so a re-open still queues, visible as undelivered with no owner."""
    return (comment_recipients(db, artifact, workspace=config.WORKSPACE) if artifact else ()) or ("",)


def document_recipients(db, comment: dict[str, Any]) -> tuple[str, ...]:
    """Who receives every comment on this comment's document; a re-open goes to exactly these."""
    return artifact_recipients(db, registry_models.get_artifact(comment["artifact_id"], db=db))


def recipients(db, comment: dict[str, Any]) -> tuple[str, ...]:
    """Resolve feedback recipients.

    An agent that left the thread or acknowledged it is not woken, unless this comment tags it;
    the document's recipients still get the person's comments. The person's own acknowledgement
    never stops replies reaching them.
    """
    document = document_recipients(db, comment)
    root = _root_comment(db, comment)
    root_id = str(root["id"] if root else comment["id"])
    ask_raised = comment["author_kind"] == "agent" and _ask_raised_to_person(db, comment)
    return _resolve(document, comment, root, _thread_facts(db, [root_id])[root_id], ask_raised=ask_raised)


def recipients_for_replies(db, document: tuple[str, ...], roots: list[dict[str, Any]]) -> dict[str, tuple[str, ...]]:
    """Who the person's next reply on each thread reaches, by the same rule as `recipients`, in a fixed number of reads.

    ``document`` is the document's recipients (`artifact_recipients`), resolved once by the caller.
    """
    facts = _thread_facts(db, [str(root["id"]) for root in roots])
    reply = {"author_kind": "user", "tagged_agent_ids": []}
    return {str(root["id"]): _resolve(document, reply, root, facts[str(root["id"])], ask_raised=False) for root in roots}


def _thread_facts(db, root_ids: list[str]) -> dict[str, dict[str, set[str]]]:
    """What the rule reads about each thread (agent authors, delivered tags, agents that left, acknowledgers), in four reads."""
    facts: dict[str, dict[str, set[str]]] = {root_id: {"authors": set(), "tagged": set(), "left": set(), "acks": set()} for root_id in root_ids}
    if not facts:
        return facts
    ids = tuple(facts)
    marks = ",".join("?" for _ in ids)
    for row in db.execute(
        f"""SELECT COALESCE(parent_id, id) AS root_id, author_thread_id FROM doc_comments
            WHERE (id IN ({marks}) OR parent_id IN ({marks})) AND author_kind='agent' AND author_thread_id IS NOT NULL""", ids + ids,
    ):
        facts[row["root_id"]]["authors"].add(str(row["author_thread_id"]))
    # A held tag does not make someone a participant until its batch is delivered.
    for row in db.execute(
        f"""SELECT COALESCE(c.parent_id, c.id) AS root_id, t.agent_id FROM doc_comment_tags t
            JOIN doc_comments c ON c.id=t.comment_id
            JOIN doc_feedback_batch_items i ON i.comment_id=c.id
            JOIN doc_feedback_batches b ON b.id=i.batch_id AND b.recipient_id=t.agent_id
            WHERE (c.id IN ({marks}) OR c.parent_id IN ({marks})) AND b.state='delivered'
              AND b.delivery_outcome='node'""", ids + ids,
    ):
        facts[row["root_id"]]["tagged"].add(str(row["agent_id"]))
    for row in db.execute(
        f"SELECT root_id, agent_id FROM doc_comment_recipient_state WHERE root_id IN ({marks}) AND left_thread=1", ids,
    ):
        facts[row["root_id"]]["left"].add(str(row["agent_id"]))
    for row in db.execute(f"SELECT root_id, actor_id FROM doc_comment_acks WHERE root_id IN ({marks})", ids):
        facts[row["root_id"]]["acks"].add(str(row["actor_id"]))
    return facts


def _resolve(
    document: tuple[str, ...], comment: dict[str, Any], root: dict[str, Any] | None, facts: dict[str, set[str]], *, ask_raised: bool,
) -> tuple[str, ...]:
    """The one rule for who a comment or reply reaches, given what is known about its thread."""
    tagged = set(comment.get("tagged_agent_ids") or ())
    resolved = {*document, *tagged}
    if comment.get("tagged_user_id") or ask_raised:
        resolved.add(USER_AUTHOR_ID)
    if root is not None:
        resolved.add(_recipient_for_author(root))
        resolved.update(facts["authors"] | facts["tagged"])
    quiet = facts["left"] | (facts["acks"] - {comment_acks.PERSON})
    resolved.difference_update(quiet - tagged)
    if comment["author_kind"] == "user":
        resolved.update(document)
    resolved.discard(_recipient_for_author(comment))
    resolved.discard("")
    return tuple(sorted(resolved))


def make_user_document_durable(db, comment: dict[str, Any]) -> None:
    """Keep a document durable, and in its owner's pane, after the user comments on it."""
    if comment["author_kind"] != "user":
        return
    db.execute(
        "UPDATE artifact_identities SET retention='durable' WHERE id=?",
        (comment["artifact_id"],),
    )
    # The comment is already written, so the document is exempt from here on.
    exemption_restore.restore_exempt_owner_row(
        db, artifact_id=comment["artifact_id"], trigger="user_comment",
    )


def emit_comment_created(db, comment: dict[str, Any]) -> None:
    """Append the passive artifact event for one newly created comment."""
    artifact = registry_models.get_artifact(comment["artifact_id"], db=db)
    if artifact is None:
        return
    raw = {
        "document_id": artifact["external_id"],
        "comment_id": comment["id"],
        "author": comment["author"],
        "anchor": comment.get("anchor_text"),
        "version": artifact.get("updated_at") or comment["created_at"],
    }
    envelope = normalize("document", raw)
    registry_models.record_artifact_change(
        artifact_id=comment["artifact_id"],
        internal_event=envelope.type,
        external_id=envelope.event_id,
        summary=f"{comment['author']} commented on {document_name(artifact)}.",
        provenance={**envelope.provenance, "event_id": envelope.event_id},
        actor_thread_id=comment.get("author_thread_id"),
        db=db,
    )
