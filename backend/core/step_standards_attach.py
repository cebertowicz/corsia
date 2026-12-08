"""Where standards reach a plan reply: the entry points the plan tools and the trial draw call.

The files, receipts and wording are in ``core.step_standards``; this module only decides, for each
kind of read or call, whether to deliver the text, list the files, or leave the reply alone.
"""
from __future__ import annotations

import sqlite3
from typing import Callable

from loguru import logger

from core.step_standards import (
    RECEIPT_ERROR, StepStandards, _recorded, _workflow_ref, may_owe, resolve_files,
)
from core.step_standards_reply import listing


def attach_listing(db: sqlite3.Connection, facts: dict, *, node_id: str) -> None:
    """Add the later-read form (paths and the revision sent) to a read of a step; a failure never fails the read."""
    try:
        if "standards" in facts:
            return
        files = resolve_files(db, node_id)
        if not files:
            return
        _, delivered = _recorded(db, node_id)
        fragment = listing(files, delivered)
        if fragment is not None:
            facts["standards"] = fragment
    except Exception:  # noqa: BLE001 - standards never fail a plan read
        logger.exception("standards listing failed for step {}", node_id)


def deliver_alone(
    db: sqlite3.Connection, facts: dict, *, thread_id: str, node_id: str, only_due: bool = False,
) -> None:
    """Deliver at a point that draws no trials: the doer's first read or plan call after a wake.

    ``only_due`` first asks the cheap question — receipts and each candidate's revision — so a step
    that owes nothing never pays the owner scan, the reads or the reply sizing.
    """
    try:
        if only_due and not may_owe(db, node_id):
            return
        delivery = StepStandards(db, facts, thread_id=thread_id, node_id=node_id)
        if delivery.prepare():
            delivery.finish(only_due=only_due)
    except Exception:  # noqa: BLE001 - standards never fail a plan call
        logger.exception("standards delivery failed for step {}", node_id)
        facts["receipt_error"] = RECEIPT_ERROR


def _doing(db: sqlite3.Connection, thread_id: str, node_id: str | None) -> str | None:
    """The workflow step ``thread_id`` runs in its own plan: ``node_id``, or its current task when None.

    Both reads are the plans facade's: ``node_row`` for a step's ref (core.step_standards._workflow_ref)
    and ``attributed_selection`` for the doer's selected node.
    """
    from plans.public import attributed_selection

    if node_id is not None and _workflow_ref(db, node_id) is None:
        return None
    selected = attributed_selection(db, thread_id)
    current = None if selected is None else str(selected["node_id"])
    if current is None or (node_id is not None and current != node_id):
        return None
    if node_id is None and _workflow_ref(db, current) is None:
        return None
    return current


def attach_at_own_read(db: sqlite3.Connection, facts: dict, *, thread_id: str, node_id: str | None) -> None:
    """Add a step's standards to a read of the caller's own plan.

    The doer's first read of its current step after a wake, slot return or watch
    return delivers them (a status read only when they are due); any other read
    of a step lists its files and the revision sent. Draws no trials.
    """
    try:
        current = _doing(db, thread_id, node_id)
    except Exception:  # noqa: BLE001 - standards never fail a plan read
        logger.exception("standards attribution failed for {}", node_id)
        return
    if current is not None:
        deliver_alone(db, facts, thread_id=thread_id, node_id=current, only_due=node_id is None)
    elif node_id is not None:
        attach_listing(db, facts, node_id=node_id)


def attach_at_call(db: sqlite3.Connection, facts: dict, *, thread_id: str, node_id: str) -> None:
    """Add a step's standards to the doer's first plan call on it, when the result carries none yet."""
    if "standards" in facts:
        return
    try:
        current = _doing(db, thread_id, node_id)
    except Exception:  # noqa: BLE001 - standards never fail a plan call
        logger.exception("standards attribution failed for {}", node_id)
        return
    if current is not None:
        deliver_alone(db, facts, thread_id=thread_id, node_id=current, only_due=True)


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
    except Exception:  # noqa: BLE001 - standards never fail a plan call
        logger.exception("standards delivery failed for step {}", node_id)
        standards = None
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
            except Exception:  # noqa: BLE001 - standards never fail a plan call
                logger.exception("standards delivery failed for step {}", node_id)
