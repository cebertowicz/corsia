"""Which task was asked, for any task or workflow step handed on from it.

A step's own fields say what one step does. What was asked is the goal and the
done-when list of the whole piece of work, and they live on the plain phase the
workflow's run sits under, possibly in the plan of the agent that handed the work
on. ``resolve`` is the one place that finds that task; ``block`` is the one shape
it is sent in, whole or cut, never trimmed.

A review step that names a settle script posts its findings where people outside the
project can read them. A message that hands on such a step carries the step's text
alone, without this block: ``_withheld`` is that rule, and every route asks it
through ``resolve``. An agent's own copy (``holder``) leaves it out only below a
review handed to that agent or to one it works under, not for one in its own plan.

Every read is by id or by a worker's own thread; nothing here scans ``plan_nodes``
or stores anything.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import logging
from typing import Any, TypeVar

from plans import service

logger = logging.getLogger(__name__)
T = TypeVar("T")


@dataclass(frozen=True)
class RunGoal:
    """The workflow run's own goal, where it says something the task's does not.

    Every field is the node's that holds the goal, which a run that inherited its
    goal is not; ``plan_thread`` owns that node's plan, not always the piece's.
    """

    node_id: str
    title: str
    requirements_revision: int
    intent: str
    plan_thread: str | None


@dataclass(frozen=True)
class Asked:
    """The piece of work a task belongs to; ``plan_thread`` owns the plan it is in.

    ``source`` is the node the piece's goal is read from, the piece itself unless it takes
    another task's. ``run_source`` is the one the run's goal is read from, also when that
    goal says no more than the piece's and ``run_goal`` is left out.
    """

    node_id: str
    title: str
    requirements_revision: int
    intent: str
    acceptance_criteria: str
    plan_thread: str | None
    run_goal: RunGoal | None = None
    run_source: str | None = None
    source: str | None = None


@dataclass
class _Trail:
    """The way up from one task to its piece of work, across every plan it was handed through."""

    nodes: list = field(default_factory=list)
    workers: list[str] = field(default_factory=list)
    piece: Any = None
    run: Any = None


class Reads:
    """The lookups ``resolve`` makes, each made once however many readers one write tells.

    For one write or one read only: nothing here sees a later change to a plan.
    """

    def __init__(self, db) -> None:
        self.db = db
        self._kept: dict[tuple, Any] = {}

    def _once(self, key: tuple, read: Callable[[], Any]) -> Any:
        if key not in self._kept:
            self._kept[key] = read()
        return self._kept[key]

    def node(self, node_id: str):
        return self._once(("node", node_id), lambda: service._node_row(self.db, node_id))

    def goal(self, node_id: str):
        """The node that holds this one's goal."""
        from plans import intent_creation

        return self._once(("goal", node_id), lambda: intent_creation.canonical(self.db, node_id))

    def plan_thread(self, node) -> str | None:
        """The thread that owns the node's plan."""
        def read() -> str | None:
            plan = service._plan_row(self.db, node["plan_id"])
            return str(plan["owner_id"]) if plan["owner_kind"] == "thread" else None

        return self._once(("owner", node["plan_id"]), read)

    def handed(self, thread: str):
        """The open task this thread was handed."""
        from plans import delegation

        return self._once(("handed", thread), lambda: delegation.handed_task(thread, db=self.db))

    def named_on(self, thread: str) -> list[str]:
        """Every unarchived task that names this thread as its worker, finished ones too."""
        from plans.node_states import unarchived_sql

        return self._once(("named", thread), lambda: [str(row["id"]) for row in self.db.execute(
            f"SELECT n.id FROM plan_nodes n WHERE n.spawned_thread_id=? AND {unarchived_sql('n')}", (thread,))])

    def settles_by_script(self, node_id: str) -> bool:
        from plans import workflow_fields

        return self._once(("settle", node_id), lambda: bool(
            workflow_fields.creation_payload(self.db, node_id).get("workflow_settle")))

    def told(self, value: str, node, reader: str | None) -> str:
        """``value``, from ``node``'s plan, as ``reader`` may read it (``withheld_projection``)."""
        from plans import withheld_projection

        owner = self.plan_thread(node)
        if owner is None or owner == reader:
            return value

        fenced = self._once(
            ("fence", reader, owner), lambda: withheld_projection.fences_thread(self.db, reader, owner))
        return withheld_projection.project(value) if fenced else value


def resolve(
    db, node_id: str, *, worker: str | None = None, reader: str | None = None, holder: str | None = None,
    reads: Reads | None = None,
) -> Asked | None:
    """The piece of work ``node_id`` belongs to, or None when this message leaves it out.

    ``worker`` is the thread about to take the task, when the task does not name it
    yet. ``reader`` is whose project fence the text crosses. ``holder`` takes the place
    of both when nothing is handed on: the thread reading about the task it has in hand.
    ``reads`` is shared by the calls of one write that asks for many readers.
    """
    reads = reads or Reads(db)
    trail = _trail(reads, node_id)
    reader = holder or reader
    if _withheld(reads, trail, holder or worker or trail.nodes[0]["spawned_thread_id"], holder=holder):
        return None

    def told(value: str, owner) -> str:
        return reads.told(value, owner, reader)

    piece, run = trail.piece, trail.run
    source = reads.goal(str(piece["id"]))
    asked_for = str(source["intent"] or source["title"])
    run_goal = None
    goal = None if run is None else reads.goal(str(run["id"]))
    if goal is not None and goal["id"] != piece["id"] and goal["intent"] and goal["intent"] != asked_for:
        run_goal = RunGoal(
            node_id=str(goal["id"]), title=told(str(goal["title"]), goal),
            requirements_revision=int(goal["requirements_revision"]),
            intent=told(str(goal["intent"]), goal), plan_thread=reads.plan_thread(goal),
        )
    return Asked(
        node_id=str(piece["id"]), title=told(str(piece["title"]), piece),
        requirements_revision=int(piece["requirements_revision"]), intent=told(asked_for, source),
        acceptance_criteria=told(str(piece["acceptance_criteria"]), piece),
        plan_thread=reads.plan_thread(piece), run_goal=run_goal,
        run_source=None if goal is None else str(goal["id"]), source=str(source["id"]),
    )


def may_tell(db, node_id: str, *, holder: str) -> bool:
    """Whether ``holder``, reading ``node_id``, may be told more than the step's own text: ``resolve``'s own rule."""
    reads = Reads(db)
    return not _withheld(reads, _trail(reads, node_id), holder, holder=holder)


def own_piece(db, node_id: str, *, holder: str):
    """The top of ``node_id``'s work inside ``holder``'s own plan, which it can edit; None where ``resolve`` is."""
    if not may_tell(db, node_id, holder=holder):
        return None
    return _trail(Reads(db), node_id, across=False).piece


def alone(db, node, *, reader: str, reads: Reads | None = None) -> Asked:
    """One node's own fields in the shared shape, for a message about that node and not the piece above it."""
    reads = reads or Reads(db)

    def told(key: str) -> str:
        return reads.told(str(node[key] or ""), node, reader)

    return Asked(
        node_id=str(node["id"]), title=told("title"), requirements_revision=int(node["requirements_revision"]),
        intent=told("intent"), acceptance_criteria=told("acceptance_criteria"), plan_thread=reads.plan_thread(node),
    )


def _trail(reads: Reads, node_id: str, *, across: bool = True) -> _Trail:
    """Climb from one task to its piece: to the top of its plan, then on from the task that plan's worker holds.

    In one plan the piece is the plain phase above the outermost run, the run itself
    when no plain phase holds it, or the task when no run is above it. The run kept is
    the first one met, the one whose goal the task's own text comes from. The climb
    stays in the first plan when not ``across``.
    """
    trail = _Trail()
    seen: set[str] = set()
    node = reads.node(node_id)
    while True:
        branch = _branch(reads, node, seen)
        trail.nodes.extend(branch)
        trail.piece = branch[0]
        runs = [at for at, row in enumerate(branch) if row["kind"] == "phase" and row["workflow_ref"] is not None]
        if runs:
            outermost = runs[-1]
            above = branch[outermost + 1] if outermost + 1 < len(branch) else None
            trail.run = trail.run or branch[outermost]
            trail.piece = above if above is not None and above["kind"] == "phase" else branch[outermost]
        holder = reads.plan_thread(node) if across else None
        handed = None if holder is None else reads.handed(holder)
        if handed is None:
            return trail
        trail.workers.append(str(holder))
        node = handed


def _branch(reads: Reads, node, seen: set[str]) -> list:
    """``node`` and its ancestors in its own plan, nearest first; a node met twice raises."""
    branch = []
    while node is not None:
        if node["id"] in seen:
            raise service.PlanError(f"plan node {node['id']} is above itself")
        seen.add(node["id"])
        branch.append(node)
        node = None if node["parent_id"] is None else reads.node(node["parent_id"])
    return branch


def _withheld(reads: Reads, trail: _Trail, worker: str | None, *, holder: str | None = None) -> bool:
    """Whether this message leaves out what was asked, for a reviewer whose findings are posted in public.

    True for a step that names a settle script, for anything handed on from under one, and for a worker
    still named by such a step of a piece with the same goal, finished or not: it may be sent the next
    round. A step in ``holder``'s own plan does not count: that agent asked for the review and set its goal.
    """
    above = trail.nodes if holder is None else [row for row in trail.nodes if reads.plan_thread(row) != holder]
    if any(reads.settles_by_script(str(row["id"])) for row in above):
        return True
    goal = reads.goal(str(trail.piece["id"]))["id"]
    climbed = {row["id"] for row in trail.nodes}
    for thread in {name for name in (worker, *trail.workers) if name is not None}:
        for named in reads.named_on(thread):
            if named in climbed or not reads.settles_by_script(named):
                continue
            if reads.goal(str(_trail(reads, named).piece["id"]))["id"] == goal:
                return True
    return False


def forms(
    asked: Asked, *, reader_thread: str | None, in_hand: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The block every text shares, whole and in its cut form; a caller sends one of them as it is.

    ``in_hand`` when the reader has that work in hand now: the block then says the work must meet the list.
    """
    from plans.close_next_bounds import title
    from prompts import asked as text

    named = {
        "node_id": asked.node_id, "title": title(asked.title),
        "requirements_revision": asked.requirements_revision,
    }
    whole = {**named, "intent": asked.intent, "acceptance_criteria": asked.acceptance_criteria}
    run = asked.run_goal
    if run is not None:
        whole["run_goal"] = {
            "node_id": run.node_id, "requirements_revision": run.requirements_revision, "intent": run.intent,
        }
        whole["how_to_read"] = text.HOW_TO_READ

    def read_from(thread: str | None) -> str | None:
        return None if thread == reader_thread else thread

    run_read = None if run is None else (run.node_id, read_from(run.plan_thread))
    cut = {**named, "cut": text.block_cut(asked.node_id, read_from(asked.plan_thread), run_read)}
    if in_hand:
        whole["applies_to_your_work"] = text.APPLIES
        cut["applies_to_your_work"] = text.APPLIES_CUT
    return whole, cut


def block(
    asked: Asked, *, reader_thread: str | None, max_bytes: int, in_hand: bool = False,
) -> dict[str, Any]:
    """The shared block: whole within ``max_bytes`` as emitted, else its cut form."""
    from plans.close_next_bounds import json_bytes

    whole, cut = forms(asked, reader_thread=reader_thread, in_hand=in_hand)
    return whole if json_bytes(whole) <= max_bytes else cut


def beside_forms(
    db, node_id: str, *, in_hand: bool = False,
    worker: str | None = None, reader: str | None = None, holder: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``{"asked": block}`` for a message about ``node_id``, whole and cut; both empty when it is left out.

    Pass ``holder``, or ``worker`` and ``reader`` when the task is being handed on, as
    ``resolve`` takes them. A failed lookup is logged and leaves the key out.
    """
    def compose() -> tuple[dict[str, Any], dict[str, Any]] | None:
        asked = resolve(db, node_id, worker=worker, reader=reader, holder=holder)
        if asked is None:
            return None
        whole, cut = forms(asked, reader_thread=holder or reader, in_hand=in_hand)
        return {"asked": whole}, {"asked": cut}

    return or_today(node_id, compose) or ({}, {})


def beside(db, node_id: str, *, max_bytes: int, **options: Any) -> dict[str, Any]:
    """The form of ``beside_forms`` whose block fits ``max_bytes``, for a reply with a cap of its own."""
    from plans.close_next_bounds import json_bytes

    whole, cut = beside_forms(db, node_id, **options)
    return whole if not whole or json_bytes(whole["asked"]) <= max_bytes else cut


def _worded(asked: Asked, max_bytes: int) -> str:
    """The same block as a hand-over says it. Its reader never owns the piece's plan."""
    from prompts import asked as text

    fitted = block(asked, reader_thread=None, max_bytes=max_bytes)
    if "cut" not in fitted:
        return text.asked_whole(fitted)
    return _read(asked, text.asked_cut)


def _read(asked: Asked, line: Callable[..., str]) -> str:
    """What was asked as the read that returns it, in ``line``'s words."""
    run = asked.run_goal
    return line(asked.node_id, asked.plan_thread, None if run is None else (run.node_id, run.plan_thread))


def or_today(node_id: str, compose: Callable[[], T | None]) -> T | None:
    """A lookup that fails never fails the write it rides on: it is logged, and None sends the plain text."""
    try:
        return compose()
    except Exception:
        logger.warning("what was asked could not be read for plan node %s", node_id, exc_info=True)
        return None


def task_line(db, node, *, sender: str, worker: str | None) -> str | None:
    """The line naming a task handed to a helper, with what was asked; None sends the plain line.

    A worker not started yet joins the sender's project, so the sender's fence is its own.
    """
    from plans.close_next_bounds import REVISION_BRIEF_MAX_BYTES, title
    from prompts import asked as text

    def compose() -> str | None:
        asked = resolve(db, str(node["id"]), worker=worker, reader=worker or sender)
        if asked is None:
            return None
        return text.task_line(
            title=str(node["title"]), node_id=str(node["id"]), thread_id=sender,
            asked=_worded(asked, REVISION_BRIEF_MAX_BYTES),
            piece_title=None if asked.node_id == node["id"] else title(asked.title),
        )

    return or_today(str(node["id"]), compose)


def reviewer_brief(
    db, node, *, worker: str | None, reader: str | None, max_bytes: int, copied: bool,
) -> str | None:
    """The head of a reviewer's brief, with what was asked, or its read when not ``copied``; None sends the plain head."""
    from prompts import asked as text

    def compose() -> str | None:
        asked = resolve(db, str(node["id"]), worker=worker, reader=worker or reader)
        if asked is None:
            return None
        return text.REVIEWER_BRIEF.format(
            title=node["title"], check=node["acceptance_criteria"],
            asked=_worded(asked, max_bytes) if copied else _read(asked, text.asked_read),
        )

    return or_today(str(node["id"]), compose)
