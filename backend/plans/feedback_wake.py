"""Waking the agent working a page task with what just landed on its page."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from typing import Any

from core.corrections_recording import SOURCE_KIND_DOC_COMMENT
from plans import person_input
from plans.feedback_items import batch_value, wake_key, artifact_row
from plans.feedback_nodes import item_blocks


def wake_page_holder(db, node_id: str, landed: list[tuple[Any, list[dict[str, Any]]]], *,
                     lead: str = "") -> str | None:
    """Wake the agent working a page task with what just landed on it, in one wake however many batches.

    ``landed`` is (batch, items) pairs, oldest first: main taking a page that owes several batches hears
    them all in one wake. ``lead`` opens the wake (how a side run on the page ended, say).
    Returns the wake's input id, or None when the task has no one to wake. Never a cancelled or failed
    wake: one carries nothing, so the batches go out again in a re-wake named by it (``_rewake``).
    The person's items are their words and may bear on the task's
    intent; another agent's are evidence to weigh, named by the agent's display name. A wake
    with only agents' items is its own kind, so the person's transcript doesn't say they spoke.
    """
    def by_person(batch: Any, item: dict[str, Any]) -> bool:
        # An edit, and a comment reopened into this batch, are the batch author's act.
        if item["kind"] != "comment" or item.get("event") == "reopened":
            return str(batch_value(batch, "author_kind")) == "user"
        return item.get("author_kind") == "user"

    pairs = [(batch, item) for batch, items in landed for item in items]
    if not pairs:
        return None
    person = [(batch, item) for batch, item in pairs if by_person(batch, item)]
    agents = [(batch, item) for batch, item in pairs if not by_person(batch, item)]
    contexts = [str(item["thread_context"]) for _batch, item in person if item.get("thread_context")]
    if len(contexts) > 1:
        from prompts.plan_tools import bounded_text
        roots = dict.fromkeys(str(item["parent_id"]) for _batch, item in person if item.get("thread_context"))
        page = batch_value(landed[0][0], "artifact_id")
        marker = '… threads cut; read each with ' + ', '.join(
            f'doc_comments_list(artifact_id="{page}", comment_id="{root}")' for root in roots
        )
        if len(marker.encode("utf-8")) > person_input.THREAD_CONTEXT_MAX_BYTES:
            # Never the whole document's threads: an agent tagged from another project may read only its own.
            marker = ('… threads cut; read each with '
                      f'doc_comments_list(artifact_id="{page}", comment_id="<id of the comment on it>")')
        contexts = [bounded_text("\n\n".join(contexts), person_input.THREAD_CONTEXT_MAX_BYTES,
                                 measure=lambda value: len(value.encode("utf-8")), marker=marker)]

    def blocks(part: list[tuple[Any, dict[str, Any]]]) -> str:
        # Each batch's items render under that batch, in landing order; one batch reads as it always did.
        groups: dict[int, tuple[Any, list[dict[str, Any]]]] = {}
        for batch, item in part:
            groups.setdefault(id(batch), (batch, []))[1].append(
                {key: value for key, value in item.items() if key != "thread_context"})
        return "\n\n".join(item_blocks(batch, items) for batch, items in groups.values())

    said = [item for _batch, item in pairs if item["kind"] == "comment"]
    first = said[0] if said else (person or agents)[0][1]
    first_batch = landed[0][0]
    # Named by the batches it carries: a comment re-opened into a later batch is a new wake, never the
    # first one again, and the batch is given to main only once a turn takes that new wake.
    about = wake_key([str(batch_value(batch, "id")) for batch, _items in landed])
    authors = tuple(dict.fromkeys(_agent_name(batch, item) for batch, item in agents))
    source = person_input.Source(SOURCE_KIND_DOC_COMMENT, about, (blocks(person),), str(first["sort_at"]),
                                 str(batch_value(first_batch, "recipient_id")), None)
    return _rewake(db, source, lambda named: person_input.joined_reply(
        db, node_id, named,
        [str(item["id"]) for item in said], context=contexts[0] if contexts else "",
        agents=person_input.AgentItems(authors, blocks(agents)) if agents else None, person=bool(person),
        lead=lead,
    ))


def _rewake(db, source: person_input.Source, write) -> str | None:
    """Write the wake ``source`` names; while the one that identity returns is cancelled or failed, write
    the next, named by the batches and the dead wake's id. The same dead wake always names the same
    re-wake, so asking again returns it and never sends twice; None when a wake can't be written."""
    seen: set[str] = set()
    message_id = write(source)
    while message_id is not None and message_id not in seen and db.execute(
            "SELECT 1 FROM messages WHERE id=? AND delivery_state IN ('cancelled','failed')", (message_id,)
    ).fetchone():
        seen.add(message_id)
        after = hashlib.sha256(message_id.encode()).hexdigest()[:16]
        message_id = write(replace(source, id=f"{source.id}-after-{after}"))
    return None if message_id in seen else message_id


def wake_page_review(db, node_id: str, request: Any, *, lead: str = "") -> str | None:
    """Wake the agent working a page task with a review just asked of it there, in one wake.

    The wake carries the review's framing as the task now holds it, ``lead`` first. Another agent's ask is
    evidence to weigh, named by that agent; the person's ask is their words.
    Returns the wake's input id, or None when the task has no one to wake. Never a cancelled or failed
    wake: the review goes out again in a re-wake named by it (``_rewake``).
    """
    from plans.review_request_framing import REVIEW_PROVENANCE, description

    artifact = artifact_row(db, str(request["artifact_id"]))
    framing = description(str(artifact["path"] or artifact["external_id"]), request)
    person = request["requester_kind"] == "user"
    source = person_input.Source(REVIEW_PROVENANCE, str(request["id"]), (framing,) if person else (),
                                 str(request["created_at"]), str(request["reviewer_thread_id"]), None)
    return _rewake(db, source, lambda named: person_input.joined_reply(
        db, node_id, named,
        [], agents=None if person else person_input.AgentItems((str(request["requester_display"]),), framing),
        person=person, lead=lead,
    ))


def review_wake_id(node_id: str, request: Any) -> str:
    """The id of the first wake ``wake_page_review`` writes for ``request`` on this page task: the same kind and
    identity it passes ``plan_wake.append``. A re-wake's id is this id plus ``-after-`` and a hash (``_rewake``)."""
    from plans import plan_wake
    from plans.review_request_framing import REVIEW_PROVENANCE

    kind = plan_wake.INTENT_INPUT if request["requester_kind"] == "user" else plan_wake.PAGE_INPUT
    return plan_wake.wake_id(kind, node_id, REVIEW_PROVENANCE, str(request["id"]))


def _agent_name(batch: Any, item: dict[str, Any]) -> str:
    """The agent's display name for a wake line; an untitled agent's stored name is its thread id."""
    name = str((item.get("author") if item["kind"] == "comment" else item.get("actor_display")) or "").strip()
    ids = {str(item.get("author_thread_id") or ""), str(batch_value(batch, "author_id") or "")}
    return "another agent" if not name or name in ids else name
