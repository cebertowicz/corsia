"""Where standards reach a plan reply: the entry points the plan tools and the trial draw call.

The files, receipts and wording are in ``core.step_standards``; this module only decides, for each
kind of read or call, whether to deliver the text, list the files, or leave the reply alone.
"""
from __future__ import annotations

import sqlite3
from typing import Callable

from loguru import logger

from core.step_standards import (
    StepStandards, _recorded, candidate_files, may_owe, resolve_files,
)
from core.step_standards_reply import STANDARDS_ERROR, listing
from core.step_standards_told import told_of_others


def _tell_failed(db: sqlite3.Connection, facts: dict, node_id: str | None) -> None:
    """Tell the doer that a step's standards could not be delivered; never raises.

    Every plain task also passes through delivery, so the probe is ``candidate_files``: it names only
    files that exist for a workflow step. It reads no text and checks no owner, so the reply carries
    no path: a file the owner check would refuse must not reach the agent as a standard.
    """
    try:
        if node_id is None or "standards" in facts:
            return
        if candidate_files(db, node_id):
            facts["standards_error"] = STANDARDS_ERROR
    except Exception:  # noqa: BLE001 - the probe failed too: nothing is known to be owed, so nothing is said
        logger.exception("standards failure probe failed for step {}", node_id)


def attach_listing(db: sqlite3.Connection, facts: dict, *, thread_id: str, node_id: str) -> None:
    """Add the later-read form (paths and the revision sent) to ``thread_id``'s read of a step.

    A failure never fails the read.
    """
    try:
        if "standards" in facts:
            return
        files = resolve_files(db, node_id)
        if not files:
            return
        recorded = _recorded(db, node_id)
        others = told_of_others(db, reader=thread_id, node_id=node_id, files=files, recorded=recorded)
        fragment = listing(files, recorded.delivered, others)
        if fragment is not None:
            facts["standards"] = fragment
    except Exception:  # noqa: BLE001 - standards never fail a plan read
        # Log only: a listing delivers nothing that is owed, and its reader may not be the doer.
        logger.exception("standards listing failed for step {}", node_id)


def deliver_alone(
    db: sqlite3.Connection, facts: dict, *, thread_id: str, node_id: str, only_due: bool = False,
) -> None:
    """Deliver at a point that draws no trials: the doer's first read or plan call after a wake.

    ``only_due`` leaves the reply alone unless some file's text, or news of one, is still owed.
    """
    try:
        delivery = StepStandards(db, facts, thread_id=thread_id, node_id=node_id)
        if delivery.prepare():
            delivery.finish(only_due=only_due)
            if "standards" in facts:  # an earlier attempt for this same reply failed; this one sent them
                facts.pop("standards_error", None)
    except Exception:  # noqa: BLE001 - standards never fail a plan call; the doer is told they were not delivered
        logger.exception("standards delivery failed for step {}", node_id)
        _tell_failed(db, facts, node_id)


def _doing(db: sqlite3.Connection, thread_id: str, node_id: str) -> bool:
    """Whether ``node_id`` is the task Plans attributes to ``thread_id`` right now (the facade's selection read).

    The costly question on the request path, so every caller asks a cheap one first: ``may_owe`` or
    ``candidate_files``, which are also what answer for a task that is no workflow step.
    """
    from plans.public import attributed_selection

    selected = attributed_selection(db, thread_id)
    return selected is not None and str(selected["node_id"]) == node_id


def _deliver_if_due(db: sqlite3.Connection, facts: dict, *, thread_id: str, node_id: str) -> None:
    """Deliver what ``node_id`` still owes its doer; a step that owes nothing costs the receipts answer only."""
    if may_owe(db, node_id) and _doing(db, thread_id, node_id):
        deliver_alone(db, facts, thread_id=thread_id, node_id=node_id, only_due=True)


def attach_at_own_read(db: sqlite3.Connection, facts: dict, *, thread_id: str, node_id: str | None) -> None:
    """Add a step's standards to a read of the caller's own plan.

    The doer's first read of its current step after a wake, slot return or watch
    return delivers what is still owed; any other read of a step by id lists its
    files and the revision sent, and a status read then carries nothing. Draws no trials.

    A status read takes its step from the page's own ``current_task``, which the plan read already
    selected; a page that shows none (a continued section among them) attaches nothing.
    """
    try:
        if node_id is None:
            shown = facts.get("current_task")
            if isinstance(shown, dict) and shown.get("id"):
                node_id = str(shown["id"])
                _deliver_if_due(db, facts, thread_id=thread_id, node_id=node_id)
            return
        found = candidate_files(db, node_id)
        if not found:
            return
        doing = may_owe(db, node_id, found) and _doing(db, thread_id, node_id)
    except Exception:  # noqa: BLE001 - standards never fail a plan read; the doer is told they were not checked
        logger.exception("standards attribution failed for {}", node_id)
        _tell_failed(db, facts, node_id)
        return
    if doing:
        deliver_alone(db, facts, thread_id=thread_id, node_id=node_id)
    else:
        attach_listing(db, facts, thread_id=thread_id, node_id=node_id)


def attach_at_call(db: sqlite3.Connection, facts: dict, *, thread_id: str, node_id: str) -> None:
    """Add a step's standards to the doer's first plan call on it, when the result carries none yet."""
    if "standards" in facts:
        return
    try:
        _deliver_if_due(db, facts, thread_id=thread_id, node_id=node_id)
    except Exception:  # noqa: BLE001 - standards never fail a plan call; the doer is told they were not checked
        logger.exception("standards attribution failed for {}", node_id)
        _tell_failed(db, facts, node_id)


def run_with_standards(db: sqlite3.Connection, facts: dict, *, thread_id: str, node_id: str, draw: Callable):
    """Run the trial ``draw`` with this step's standards riding in its transaction; return the draw's result.

    ``draw(extra)`` is the trial draw, given the receipts' write (or None). The standards are read before
    its transaction opens, and a failure of theirs never fails the draw or the plan call. The draw's
    delivered lessons are counted against the reply's budget even when it returned them without drawing
    (already recorded): the caller adds them to the reply after this returns.
    """
    standards: StepStandards | None = None
    try:
        standards = StepStandards(db, facts, thread_id=thread_id, node_id=node_id)
        if not standards.prepare():
            standards = None
    except Exception:  # noqa: BLE001 - standards never fail a plan call; the doer is told they were not delivered
        logger.exception("standards delivery failed for step {}", node_id)
        standards = None
        _tell_failed(db, facts, node_id)
    delivered: object = None
    try:
        delivered = draw(None if standards is None else standards.in_trial_draw)
        return delivered
    except Exception:
        if standards is not None:
            standards.trial_draw_failed()
        raise
    finally:
        if standards is not None:
            try:
                lessons = delivered if isinstance(delivered, list) else None
                standards.finish(trial_lessons=lessons)
            except Exception:  # noqa: BLE001 - standards never fail a plan call; the doer is told they were not delivered
                logger.exception("standards delivery failed for step {}", node_id)
                _tell_failed(db, facts, node_id)
