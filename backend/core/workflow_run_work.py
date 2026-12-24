"""What a workflow run's tasks recorded, for ``core.workflow_verdict_read.price_snapshot``.

``sort_costs`` sorts Measurement's cost rows by task; ``turned`` and ``worked`` tell a run that did work from one
that ended with none (no call, recording gap or turn on its tasks or anywhere in the chains they hold).
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from typing import Any, Iterable, Mapping

from api.model_groups import LOCAL


def sort_costs(rows: Iterable[Mapping[str, Any]], local: set[str], unknown: set[str], priced: set[str],
               dollars: defaultdict[str, float]) -> None:
    """Each cost row's task: local (no API price), unknown (can't be priced) or priced, adding its dollars."""
    for row in rows:
        if row["outcome"] == LOCAL:
            local.add(row["task_id"])
        elif row["dollars"] is None:
            unknown.add(row["task_id"])
        else:
            priced.add(row["task_id"])
            dollars[row["task_id"]] += float(row["dollars"])


def turned(db: sqlite3.Connection, node_ids: Iterable[str]) -> set[str]:
    """The nodes among ``node_ids`` that a turn worked on (``idx_active_turns_plan_node``)."""
    return {row[0] for row in db.execute(
        "SELECT DISTINCT plan_node_id FROM active_turns WHERE plan_node_id IN (SELECT value FROM json_each(:ids))",
        {"ids": json.dumps(sorted(set(node_ids)))}).fetchall()}


def worked(ids: set[str], held: Mapping[str, set[str]], recorded: set[str], turned_ids: set[str]) -> bool:
    """Whether tasks ``ids`` hold any recorded work: a call or recording gap on one, or a turn on one or a node they
    hold (``turned_ids`` must cover both)."""
    return bool(ids & recorded or ids.union(*(held.get(task_id, ()) for task_id in ids)) & turned_ids)
