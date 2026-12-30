"""What an agent needs back about the work in its hands once its conversation was cut.

Two keys beside the thin plan status a checkpoint freezes (``plans.status_context``,
which fits them): ``asked``, the goal and done-when list of the piece of work
(``plans.asked``), and ``standards``, the files its workflow step is held to. Both come
from the agent's current task, else from the task it was handed, so a worker with no
task of its own gets them too. Each has a whole form and a shorter one naming its read.

Where ``plans.asked`` leaves the piece out, the standards stay out with it. They also
stay out when that lookup fails, since then nothing says whether they may be told.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from plans import asked as piece

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class InHand:
    """The status keys to add, whole, and the shorter form each may give way to."""

    whole: dict[str, Any] = field(default_factory=dict)
    short: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Stamp:
    """What ``in_hand`` was built from; an equal stamp later means it still holds."""

    current_id: str | None
    handed_id: str | None = None
    asked: piece.Asked | None = None


def in_hand(db, thread_id: str, current_id: str | None, *, writing: bool = False) -> InHand:
    """``asked`` and ``standards`` for the task ``thread_id`` has in hand; a failed lookup leaves its key out."""
    from prompts import asked as text

    found = InHand()
    try:
        handed, asked = _look_up(db, thread_id, current_id)
        if asked is None:
            return found
        whole, cut = piece.forms(asked, reader_thread=thread_id, in_hand=True)
    except Exception:
        logger.warning("what was asked could not be read for the plan status of thread %s", thread_id, exc_info=True)
        return found
    found.whole["asked"] = {**whole, "if_revisions_differ": text.IF_REVISIONS_DIFFER}
    found.short["asked"] = {**cut, "if_revisions_differ": text.IF_REVISIONS_DIFFER}
    try:
        _add_standards(db, found, current_id, handed, writing=writing)
    except Exception:
        logger.warning("standards could not be read for the plan status of thread %s", thread_id, exc_info=True)
    return found


def stamp(db, thread_id: str, current_id: str | None) -> Stamp:
    """What a status whose current task was ``current_id`` rests on outside the thread's own plan.

    The piece of work and the run's goal can be edited, and a task can be handed to this
    thread or taken from it, by a write to another agent's plan alone. A failed lookup
    gives a stamp with neither and logs nothing: ``in_hand`` logs the same failure.
    """
    try:
        handed, asked = _look_up(db, thread_id, current_id)
    except Exception:  # a stamp never fails an install
        return Stamp(current_id)
    return Stamp(current_id, None if handed is None else str(handed["id"]), asked)


def _look_up(db, thread_id: str, current_id: str | None) -> tuple[Any, piece.Asked | None]:
    """The task this thread was handed, if any, and what was asked of the task it has in hand."""
    from plans import delegation

    handed = delegation.handed_task(thread_id, db=db)
    node_id = current_id or (None if handed is None else str(handed["id"]))
    return handed, None if node_id is None else piece.resolve(db, node_id, holder=thread_id)


def _add_standards(db, found: InHand, current_id: str | None, handed, *, writing: bool) -> None:
    """The files of the step in hand: the current task when it is a workflow step, else the handed one.

    Checking a file's owner reads workflows from disk, which no write transaction may wait
    on, so a status built while ``writing`` names the read that lists the files instead.
    """
    from core import step_standards
    from plans import service
    from prompts import asked as text

    node, plan_thread = None if current_id is None else service._node_row(db, current_id), None
    if (node is None or node["workflow_ref"] is None) and handed is not None:
        node, plan_thread = handed, str(service._plan_row(db, handed["plan_id"])["owner_id"])
    if node is None or node["workflow_ref"] is None:
        return
    node_id = str(node["id"])
    read = text.standards_read(node_id, plan_thread)
    if writing:
        if step_standards.candidate_files(db, node_id):
            found.whole["standards"] = read
        return
    files = step_standards.attached_revisions(db, node_id)
    if files:
        found.whole["standards"] = [text.standard_sent(path, revision) for path, revision in files]
        found.short["standards"] = read
