"""One workflow run as the Workflows section reads it: its figures, its failed step and how it was caught.

Shared by the full section (``api.measurement_workflows``) and its table (``api.measurement_workflow_table``),
so a run reads the same in both. Each figure is null where the install records none.
"""
from __future__ import annotations

import sqlite3
from typing import Any, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo

from core.corrections_recording import (
    SOURCE_KIND_CHAT_COMMENT, SOURCE_KIND_DECISION_ANSWER, SOURCE_KIND_DOC_COMMENT,
    SOURCE_KIND_MESSAGE, SOURCE_KIND_SENT_BACK,
)
from core.workflow_verdicts import Run, parse_ts
from plans.public import ChangesRequested, changes_requested
from tools.workflow_task_fields import version_short_hash

#: How a run's failure came to light, as the section words it.
CAUGHT_AGENT = "agent_closed"
CAUGHT_SENT_BACK = "sent_back"
CAUGHT_LATER = "corrected_later"
#: What ``plans.run_end`` records for a step that was done, and for one the agent itself failed.
STEP_DONE = "done"
STEP_FAILED = "failed"
RUN_FAILED = "failed"
#: Person-sourced corrections: a later correction, as opposed to the person sending a step back.
_PERSON_SOURCES = frozenset({SOURCE_KIND_MESSAGE, SOURCE_KIND_DOC_COMMENT, SOURCE_KIND_CHAT_COMMENT,
                             SOURCE_KIND_DECISION_ANSWER})


def change_requests(db: sqlite3.Connection, runs: Iterable[Run]) -> dict[str, list[ChangesRequested]]:
    """Each run's Request changes answers, by run id, read once for all of ``runs``; a run with none is absent."""
    run_of = {node_id: run.run_id for run in runs for node_id in run.node_ids}
    asked: dict[str, list[ChangesRequested]] = {}
    for answer in changes_requested(db, run_of):
        asked.setdefault(run_of[answer.node_id], []).append(answer)
    return asked


def run_row(run: Run, record: Mapping[str, Any] | None, asked: Sequence[ChangesRequested],
            titles: Mapping[str, str], agent: dict[str, Any] | None, working: float | None,
            zone: ZoneInfo) -> dict[str, Any]:
    """One run as the section reads it, with null for every figure this install does not record.

    ``asked`` is the run's own answers from ``change_requests``.
    """
    return {
        "run_id": run.run_id,  # the run's root plan node, which is what the plan surface opens
        "started": parse_ts(run.started_at).astimezone(zone).date().isoformat(),
        "version": version_short_hash(run.version),
        "version_id": run.version,
        "agent": agent,
        "cost": run.cost,
        "cost_without_local": run.cost_without_local,  # dollars cover the priced calls; local calls have no list price
        "worked": run.worked,  # False: ended with no recorded work, so left out of the cost and time averages
        "minutes": None if working is None else round(working / 60, 1),
        "failed_step": _failed_step(record, titles),
        "focus_node_id": _failed_step_id(record) or run.run_id,
        "caught": _caught(run, record, asked),
        "gate_rounds": _gate_rounds(record),
        "corrections": None if run.terminal_at is None else _corrections(run, asked),
        "finished": record is not None,
        "first_try": None if record is None else all(
            step["state"] == STEP_DONE and int(step["rounds"]) == 0 and
            step.get("gate_answer") != "changes_requested"
            for step in record["steps"] if step["required"]),
        "owner_measure": None,  # No per-run owner measure exists yet: read_snapshot fills Run.kpi_rows only through a KpiReader, which nothing on dev passes.
    }


def _corrections(run: Run, asked: Sequence[ChangesRequested]) -> int:
    """How many times the person asked for a change, sent work back or corrected it, each counted once.

    A Request changes adds one unless the count already has it: as the rejection that recorded it, or as a
    comment left with it that is itself a correction.
    """
    counted = {(fact.source_kind, fact.source_id) for fact in run.corrections if fact.is_correction and
               (fact.source_kind in _PERSON_SOURCES or fact.sent_back_by_person)}
    comments = {source_id for kind, source_id in counted if kind == SOURCE_KIND_DOC_COMMENT}
    return len(counted) + sum(1 for answer in asked if (SOURCE_KIND_SENT_BACK, answer.rejection) not in counted
                              and not answer.comments & comments)


def _failed_step(record: Mapping[str, Any] | None, titles: Mapping[str, str]) -> str | None:
    """The title of the required step the run's record does not settle as done, or None.

    ``plans.run_end`` owns whether the run failed at all, and records its steps in definition order;
    this names the first required step it did not settle as done and reads that node's title.
    """
    node_id = _failed_step_id(record)
    return titles.get(node_id) if node_id else None


def _failed_step_id(record: Mapping[str, Any] | None) -> str | None:
    if record is None or record.get("outcome") != RUN_FAILED:
        return None
    for step in record["steps"]:
        if step["required"] and step["state"] != STEP_DONE and step["node_ids"]:
            return str(step["node_ids"][-1])
    return None


def _caught(run: Run, record: Mapping[str, Any] | None, asked: Sequence[ChangesRequested]) -> str | None:
    """How the run came to light as wrong: the agent's own failed step, the person's send-back, or their later correction.

    The order is the order the facts can arrive: a failed required step fails its run once the run's work
    settles (``plans.run_end.fail_run`` closes what depends on it), a person's send-back keeps it running,
    and a correction follows a run that settled. A run that settled clean and was never corrected reads None; a run whose only
    not-done step was closed some other way (the person's Won't do, a handed-off gate) reads None too, as
    does one only an agent's review sent back, since none of the three words fits it.
    """
    if record is not None and any(step["required"] and step["state"] == STEP_FAILED for step in record["steps"]):
        return CAUGHT_AGENT
    if (asked or any(fact.sent_back_by_person for fact in run.corrections) or
            record is not None and any(step.get("gate_answer") == "changes_requested" for step in record["steps"])):
        return CAUGHT_SENT_BACK
    if any(fact.is_correction and fact.source_kind in _PERSON_SOURCES for fact in run.corrections):
        return CAUGHT_LATER
    return None


def _gate_rounds(record: Mapping[str, Any] | None) -> int | None:
    """How many times the run went through its acceptance gate, or None when it has none.

    ``plans.run_end`` records each step's re-runs as ``rounds`` (0 for a step tried once) and names a
    step's gate mode only for an acceptance gate, so one gate step's rounds plus its first try is the run's.
    """
    if record is None:
        return None
    gates = [step for step in record["steps"] if step["gate_mode"] is not None]
    return sum(int(step["rounds"]) + 1 for step in gates) if gates else None
