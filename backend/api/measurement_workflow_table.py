"""The Workflows table: one row per workflow with the figures the page's table shows, paged for any reader.

The page's table and an agent's ``corsia_api`` read are the same rows, so no figure exists only on the screen.
A row is built by the same functions as the opened workflow's entry (``api.measurement_workflows``), over the
same runs, so the two never disagree:

* ``runs``, ``measures`` and ``cost_partial`` are the scope's runs that started in the page's window, read
  row by row (``api.measurement_workflow_rows.run_row``) and priced by the page's own price chain.
  ``cost_partial`` marks a figure that covers priced calls only: some runs have no price, or a run's
  dollars leave out its local calls.
* ``history_runs``, ``versions`` and ``version`` count the scope's judged runs from the first, as the opened
  workflow's ``history`` and ``versions`` do; they need no price, so the history is never priced here.
* ``verdict`` is the engine's call on the current version, read as the opened workflow reads it.

Only the window's runs on the requested page are priced and read run by run, which is what keeps the table
fast on an install with a long workflow history. They are priced as one part of the scope's runs, so a run's
cost is the same on every page size and in the opened workflow. ``measures`` carries the four figures a row shows: working
time is read only for an opened workflow, and the owner's own measure has no per-run reader yet.
"""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from typing import Any

from api.measurement_workflow_engine import priced_scope_runs, verdicts as _verdicts
from api.measurement_workflow_history import measures as _measures
from api.measurement_workflow_rows import change_requests, run_row
from api.measurement_workflow_threads import labels as _labels
from core.measurement_scope import Grain, parse_zone
from core.workflow_verdict_types import Snapshot
from core.workflow_verdicts import parse_ts
from plans.public import run_end_records
from tools.workflow_task_fields import version_short_hash

#: Rows per page when the reader names no ``limit``: about 20 KB, inside an agent tool's response cap.
PAGE = 25
#: The figures a table row shows (``api.measurement_workflow_history.MEASURES`` names every figure).
ROW_MEASURES = ("first_try", "corrections", "gate_rounds", "cost")


def table(db: sqlite3.Connection, full: Snapshot | None, root_ids: frozenset[str], in_window: frozenset[str],
          grain: Grain, *, offset: int = 0, limit: int = PAGE) -> dict[str, Any]:
    """One page of rows, biggest first by runs in the window, then by reference, as the section orders them.

    ``full`` is the unpriced history ``read_snapshot`` returns for the scope's workflows, ``root_ids`` the
    scope's runs and ``in_window`` those that started in the window. ``total`` counts every row, and
    ``next_offset`` is where the next page starts, null on the last.
    """
    scoped = {history.ref: history for history in (full.workflows if full else ())
              if any(run.run_id in root_ids for run in history.runs)}
    windowed = {ref: [run for run in history.runs if run.run_id in root_ids and run.run_id in in_window]
                for ref, history in scoped.items()}
    order = sorted(scoped, key=lambda ref: (-len(windowed[ref]), ref))
    page = order[offset:offset + limit]
    following = offset + limit if offset + limit < len(order) else None
    if not page or full is None:
        return {"workflows": [], "total": len(order), "offset": offset, "next_offset": following}
    page_full = replace(full, workflows=tuple(history for history in full.workflows if history.ref in set(page)))
    keep = frozenset(run.run_id for ref in page for run in windowed[ref])
    priced = {run.run_id: run for history in priced_scope_runs(db, page_full, keep, full, root_ids).workflows
              for run in history.runs}
    records = run_end_records(db, sorted(keep))
    asked = change_requests(db, (run for ref in page for run in windowed[ref]))
    zone = parse_zone(grain.zone)
    verdicts, _calls = _verdicts(db, page_full)
    labels = _labels(db, {owner for ref in page if (owner := scoped[ref].owner)})
    rows = []
    for ref in page:
        history = scoped[ref]
        runs = [run_row(priced[run.run_id], records.get(run.run_id), asked.get(run.run_id, ()), {}, None, None, zone)
                for run in windowed[ref]]
        mine = sorted((run for run in history.runs if run.run_id in root_ids),
                      key=lambda run: (parse_ts(run.started_at), run.run_id))
        versions = list(dict.fromkeys(run.version for run in mine))
        current = versions[-1]
        figures = _measures(runs)
        rows.append({
            "ref": ref,
            "name": None,  # no source records a workflow's human name; see api.measurement_workflows
            "owner": None if history.owner is None else {"id": history.owner, "label": labels.get(history.owner)},
            "runs": len(runs),
            "history_runs": len(mine),
            "versions": len(versions),
            "version": {"id": current, "label": version_short_hash(current),
                        "started": parse_ts(history.first_use(current)).astimezone(zone).date().isoformat()},
            "verdict": verdicts.get(ref),
            "measures": {key: figures[key] for key in ROW_MEASURES},
            "cost_partial": _cost_partial(runs),
        })
    return {"workflows": rows, "total": len(order), "offset": offset, "next_offset": following}


def _cost_partial(runs: list[dict[str, Any]]) -> bool:
    """Whether the row's cost covers priced calls only: a run's dollars leave out its local calls, or some
    runs have a price and some none."""
    if any(run["cost_without_local"] for run in runs):
        return True
    return any(run["cost"] is None for run in runs) and any(run["cost"] is not None for run in runs)
