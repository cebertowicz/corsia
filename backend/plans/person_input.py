"""Wake the owner working a page task with what just joined it: the person's words, other agents' items, or both."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from plans import node_states, service

#: Bound on the earlier comments sent beside the person's words; the words themselves are never cut.
THREAD_CONTEXT_MAX_BYTES = 1200
_RUNNING = ("running", "review")


@dataclass(frozen=True)
class Source:
    """The delivered reply and its original source."""

    kind: str
    id: str
    parts: tuple[str, ...]
    said_at: str
    thread_id: str
    project_id: str | None
    links: tuple[str, ...] = ()

    @property
    def words(self) -> str:
        return "\n".join(self.parts)


@dataclass(frozen=True)
class AgentItems:
    """Other agents' items in a page wake: their display names, and the items' blocks."""

    authors: tuple[str, ...]
    blocks: str


def running(db, nodes) -> list[tuple]:
    """Keep the tasks that are selected, delegated or awaiting review, with their plans."""
    from plans import admission, delegation

    plans: dict[str, sqlite3.Row] = {}
    pairs = []
    for node in nodes:
        if node_states.retired(node) or node["state"] not in ("active", "review_requested"):
            continue
        plan = plans.get(str(node["plan_id"]))
        if plan is None:
            plan = plans[str(node["plan_id"])] = service._plan_row(db, node["plan_id"])
        if plan["state"] == "active":
            pairs.append((node, plan))
    projected = admission.project_many(pairs, db=db) if pairs else {}
    return [
        (node, plan) for node, plan in pairs
        if projected[str(node["id"])]["condition"] in _RUNNING
        or (node["state"] == "active" and delegation._valid_structured_epoch(node, db) is not None)
    ]


def joined_reply(db, node_id: str, source: Source, comment_ids: list[str], *, context: str = "",
                 agents: AgentItems | None = None, person: bool = True, lead: str = "") -> str | None:
    """Wake the owner working a task that new items on its page just joined.

    ``source`` names the wake and, when ``person``, carries the person's words; ``agents`` adds
    other agents' items, which are evidence and never the task's intent. ``lead``, when given, opens
    the wake (how a side run on the page ended, say).
    """
    from plans import admission_projection

    node = service._node_row(db, node_id)
    recipient = admission_projection.executor_of(node, service._plan_row(db, node["plan_id"]))
    if recipient is None:
        return None
    return _append(db, source, node, recipient, answer=comment_ids, context=context, agents=agents, person=person,
                   lead=lead)


def _append(db, source: Source, node, recipient: str, *, answer: list[str],
            context: str = "", agents: AgentItems | None = None, person: bool = True, lead: str = "") -> str | None:
    from plans import plan_wake

    return plan_wake.append(
        db, recipient=recipient, kind=plan_wake.INTENT_INPUT if person else plan_wake.PAGE_INPUT,
        subject_id=str(node["id"]),
        revision=source.kind, about=source.id, plan_id=str(node["plan_id"]),
        open_node_id=str(node["id"]),
        content=_content(db, node, source, recipient, answer, context=context, agents=agents, person=person,
                         lead=lead),
    )


def _content(db, node, source: Source, recipient: str, answer: list[str], *, context: str = "",
             agents: AgentItems | None = None, person: bool = True, lead: str = "") -> str:
    from plans import plan_wake
    from plans.close_next_bounds import title as bounded_title
    from prompts import plan_wakes as wakes

    title = bounded_title(str(node["title"]))
    revision = int(node["requirements_revision"])
    line, facts = _person_line(db, node, recipient, title, revision) if person else ("", {})
    lines = [line] if person else []
    lines += [wakes.WAKE_PAGE_INPUT.format(title=title, requirements_revision=revision, author=author)
              for author in (agents.authors if agents else ())]
    lines += [wakes.INTENT_INPUT_ANSWER_REPLY.format(comment_id=comment_id) for comment_id in answer]
    text = " ".join(lines)
    if agents and agents.blocks:
        text = f"{text}\n\n{agents.blocks}"
    if lead:
        text = f"{lead}\n\n{text}"
    if person:
        facts["intent_input"] = {
            "node_id": str(node["id"]), "requirements_revision": revision, "title": title,
            "source_kind": source.kind, "said_at": source.said_at,
            "words": source.words,
        }
    if context:
        facts["thread_context"] = context
    return plan_wake.with_next(db, service.ensure_plan("thread", recipient, db=db).id, recipient, text, **facts)


def _person_line(db, node, recipient: str, title: str, revision: int) -> tuple[str, dict]:
    """Point the person's words at the task that holds the goal, in the recipient's own plan, and show that task.

    The page task sits beside the work it is about, so the climb starts from the task
    that owns the document and stops where the recipient can still edit. With no owning
    task it is the page task. The block beside the line is always the task the line names:
    an edit replaces that task's whole list, so its reader has to see it first.
    """
    from plans import asked, comment_task_spot
    from plans.close_next_bounds import ASKED_MAX_BYTES, title as bounded_title
    from prompts import plan_wakes as wakes

    def compose() -> tuple[str, dict] | None:
        page = db.execute(
            "SELECT artifact_id FROM plan_node_artifact_links WHERE node_id=? AND role='input'"
            " ORDER BY created_at LIMIT 1", (node["id"],),
        ).fetchone()
        owning = None if page is None else comment_task_spot.owning_node(db, str(node["plan_id"]), page["artifact_id"])
        about = str((owning or node)["id"])
        piece = asked.own_piece(db, about, holder=recipient)
        if piece is None:
            return None
        told = asked.resolve(db, about, holder=recipient)
        if told is None or told.node_id != piece["id"]:  # a helper's own task, not the whole piece above it
            told = asked.alone(db, piece, reader=recipient)
        line = wakes.INTENT_INPUT_ON_PIECE.format(
            title=bounded_title(str(piece["title"])), requirements_revision=piece["requirements_revision"],
            node_id=piece["id"],
        )
        return line, {"asked": asked.block(
            told, reader_thread=recipient, max_bytes=ASKED_MAX_BYTES, in_hand=True)}

    return asked.or_today(str(node["id"]), compose) or (
        wakes.WAKE_INTENT_INPUT.format(title=title, requirements_revision=revision), {})
