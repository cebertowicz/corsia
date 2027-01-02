"""The two reads the Workflows table and one opened workflow share: a part of the scope's runs, priced, and
where each workflow's current version stands with the engine.

Both readers (``api.measurement_workflow_table`` and ``api.measurement_workflows``) import them from here, so
neither reaches into the other and a row and the opened workflow price and judge runs the same way.
"""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from typing import Any

from core.workflow_verdict_rules import compute
from core.workflow_verdict_types import Snapshot, subject_of


def priced_scope_runs(db: sqlite3.Connection, part: Snapshot, keep: frozenset[str], full: Snapshot,
                      root_ids: frozenset[str]) -> Snapshot:
    """The ``keep`` runs of this part of the scope's snapshot, from its first run to its latest, priced.

    ``read_snapshot`` reads every run of the named workflows on this install, so the scope's run ids decide
    what is kept; the weekly trends and version summaries need every one of them, not only the window's.
    Only ``keep`` is priced, as one part of the scope's runs (``root_ids`` in ``full``), so each run's cost is
    the one pricing the whole scope at once gives it, whichever part a reader asks for.
    """
    from core.workflow_verdict_read import price_snapshot

    def narrow(snapshot: Snapshot, ids: frozenset[str]) -> Snapshot:
        return replace(snapshot, workflows=tuple(
            replace(history, runs=tuple(run for run in history.runs if run.run_id in ids))
            for history in snapshot.workflows), plans={}, reached=frozenset())

    narrowed = narrow(part, keep)
    among = [run for history in narrow(full, root_ids).workflows for run in history.runs]
    return price_snapshot(db, narrowed, among=among, nested_runs=True) if keep else narrowed


def verdicts(db: sqlite3.Connection, full: Snapshot) -> tuple[dict[str, dict[str, Any] | None], dict[str, list[dict[str, Any]]]]:
    """Where each workflow's current version stands with the engine, over its full history.

    ``workflow_verdict_rules.compute`` is the evaluator's own assembly — the recorded plan where a version
    has one, a frozen plan otherwise — so the floors, the next look and the reason words are the engine's,
    never recomputed here. A version whose verdict was reached is read from its record instead, because the
    engine never recomputes one. Null only where no run of the workflow carries an exact version: there is
    nothing to compare, and no zero is standing in for it.
    """
    from core.workflow_verdict_evaluator import reached_detail

    current = {history.ref: (versions[-1] if (versions := history.versions()) else None)
               for history in full.workflows}
    subjects = {subject_of("workflow", ref, version) for ref, version in current.items() if version}
    stored = reached_detail(db, sorted(subjects & full.reached))
    open_versions = {evaluation.subject: evaluation.verdict for evaluation in compute(full)}
    found: dict[str, dict[str, Any] | None] = {}
    calls: dict[str, list[dict[str, Any]]] = {}
    for ref, version in current.items():
        subject = subject_of("workflow", ref, version) if version else ""
        if subject in stored:
            record = stored[subject]
            found[ref] = {"word": record["word"], "reason": record["reason"],
                          "look": record.get("look"), "inputs": dict(record.get("inputs") or {})}
            calls[ref] = [{"name": call[0], "call": call[1], "reason": call[2]}
                          for call in record.get("calls", []) if len(call) >= 3]
        elif subject in open_versions:
            verdict = open_versions[subject]
            found[ref] = {"word": verdict.word, "reason": verdict.reason, "look": verdict.look,
                          "inputs": dict(verdict.inputs)}
            calls[ref] = [{"name": call.name, "call": call.call, "reason": call.reason} for call in verdict.calls]
        else:
            # No run of this workflow carries an exact version, so there is no version to compare.
            found[ref] = None
    return found, calls
