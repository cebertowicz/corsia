"""Tool results per tool: how big results are, how often a tool is called, how often it fails.

``audit_read`` reports what each tool's results cost the agent that reads them, so that an
oversized result can be found and fixed. The source is the tool rows themselves --
``messages`` with ``role='tool'``, in the caller's threads -- whose stored metadata already
carries the tool's name, the byte count of its result and whether it failed. Nothing here
records, stores or indexes anything: it reads.

Three rules come from how those rows are written, and each keeps one number honest:

* The size is the recorded byte count and nothing else. Retention replaces an old payload
  with a stub and removes the count in the same write
  (``core.thread_lifecycle_trims._trim_batch``), so a stub's own length is not its result's
  size: a row with no count is ``size_unknown``, never zero.
* ``is_error`` is written only when a result failed (``core.tool_result_delivery.
  _result_metadata``, which sets the key inside ``if is_error:``), so a row without it
  succeeded. Errors are the rows that say so, and no unknown-error bucket is reported.
* Whether the agent saw a whole result is an estimate, and a low one. The
  projection previews a result over ``HARNESS_TOOL_RESULT_BUDGET_TOKENS`` by estimating the
  tokens of its text (``core.token_estimation._estimate_tokens``, whose baseline is three
  characters to a token and whose floors only raise that), so ``over_view_est`` counts
  results over three bytes per token: an ASCII result past that cut is over the budget
  whatever the floors do. It misses dense text under that cut: a long run with no space in
  it is estimated at one token per character, so compact JSON is previewed at a third of
  that length, and the rows store a byte count, not how dense the text was. Text holding
  multi-byte characters is measured in bytes rather than characters, so it can differ too,
  and no number here is a verdict on one result.

The name is ``COALESCE(tool_name, name)`` because the ``tool_call`` wrapper stores the real
tool under ``tool_name`` and the wrapper itself under ``name``
(``tools.tool_surface.dispatch_metadata``), then ``tools.catalog.normalize_tool_name`` folds
the harness spellings onto one name. A row naming no tool reports as ``unnamed`` rather than
vanishing from the totals.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import datetime

from api.measurement_updates import nearest_rank
from core.tool_result_projection import HARNESS_TOOL_RESULT_BUDGET_TOKENS
from core.tool_row_metadata import readable_json_sql
from infra.audit_reads import MAX_ROWS
from tools.catalog import normalize_tool_name

#: ``over_view_est``'s cut in bytes: the agent's view budget at the estimate's own rate.
#: Three bytes per token, because ``_estimate_tokens``' baseline is ``len(text) // 3`` and
#: its floors only raise that estimate, so an ASCII result past this cut is over the
#: budget whatever they are. A dense or multi-byte result can differ (see the module
#: docstring).
OVER_VIEW_BYTES = HARNESS_TOOL_RESULT_BUDGET_TOKENS * 3
#: A tool row whose metadata names no tool.
UNNAMED = "unnamed"
#: The row that sums every tool past ``MAX_ROWS``, the row limit every audit read shares.
OTHER = "other"
#: The counters every tool row and the totals carry.
_COUNTED = ("calls", "bytes", "errors", "over_view_est", "size_unknown", "unreadable")
#: Metadata ``json_extract`` can read, by the guard shared with ``jobs.machinery_cost``
#: (``core.tool_row_metadata``). A row outside it would raise ``malformed JSON`` and refuse the
#: whole read, so it is counted instead: a call, unnamed, of unknown size, and ``unreadable``.
#: NULL metadata stays readable.
_READABLE = f"(messages.metadata IS NULL OR {readable_json_sql('messages.metadata')})"

#: The window over a stored message time: the text bound the index can use, and
#: ``julianday()`` for a row stored in another ISO form (``infra.audit_plan_activity``).
_WINDOW = (
    "messages.created_at>=:since_text AND messages.created_at<:until_text "
    "AND julianday(messages.created_at)>=julianday(:since) "
    "AND julianday(messages.created_at)<julianday(:until)"
)

#: One stored tool row's three facts, read behind the same guard as
#: ``jobs.machinery_cost.TOOL_ROWS_SQL``, over the caller's threads. Archived threads stay in scope, as
#: ``api.audit_usage_by_kind`` and ``api.audit_review_rounds`` scope them.
_ROWS_SQL = (
    f"SELECT NOT {_READABLE} AS unreadable, "
    f"CASE WHEN {_READABLE} THEN COALESCE(json_extract(messages.metadata,'$.tool_name'), "
    "json_extract(messages.metadata,'$.name')) END AS name, "
    f"CASE WHEN {_READABLE} THEN json_extract(messages.metadata,'$.tool_result_byte_count') "
    "END AS recorded_bytes, "
    f"CASE WHEN {_READABLE} THEN CASE WHEN json_type(messages.metadata,'$.is_error')='true' "
    "THEN 1 ELSE 0 END ELSE 0 END AS failed "
    "FROM threads t INDEXED BY idx_threads_user "
    "CROSS JOIN messages INDEXED BY idx_messages_session ON messages.thread_id=t.id "
    "WHERE t.user_id=:user_id AND messages.role='tool' AND " + _WINDOW
)


def _naive_bound(value: str) -> str:
    """The bound as naive UTC text, the form ``messages.created_at`` is stored in."""
    return datetime.fromisoformat(value).replace(tzinfo=None).isoformat()


def read_tool_results(db: sqlite3.Connection, user_id: str, since: str, until: str,
                      limit: int) -> list[dict]:
    """Return the window's totals beside one row per tool, biggest result total first.

    The tools are nested in one row, so the shared ``MAX_ROWS`` is applied to them here:
    that many tools are listed and the rest fold into ``other``. Sizes are the recorded byte
    counts alone; the mean is over the results that have one, rounded to the nearest byte,
    and ``p95_bytes`` is the nearest-rank 95th percentile of those same sizes, so a short
    history reports a size that occurred and never an interpolated one.
    """
    tools: dict[str, dict[str, int]] = {}
    sizes: dict[str, list[int]] = {}
    params = {"user_id": user_id, "since": since, "until": until,
              "since_text": _naive_bound(since), "until_text": _naive_bound(until)}
    for row in db.execute(_ROWS_SQL, params):
        name = normalize_tool_name(row["name"]) or UNNAMED
        counted = tools.setdefault(name, dict.fromkeys(_COUNTED, 0))
        counted["calls"] += 1
        counted["errors"] += int(row["failed"])
        counted["unreadable"] += int(row["unreadable"])
        recorded = row["recorded_bytes"]
        # A recorded count is an integer or absent; anything else is not a size.
        if isinstance(recorded, int) and not isinstance(recorded, bool):
            counted["bytes"] += recorded
            counted["over_view_est"] += recorded > OVER_VIEW_BYTES
            sizes.setdefault(name, []).append(recorded)
        else:
            counted["size_unknown"] += 1

    totals = _sum(tools, tools)
    ordered = sorted(tools, key=lambda name: (-tools[name]["bytes"], name))
    listed, folded = ordered[:MAX_ROWS], ordered[MAX_ROWS:]
    rows = [_row(name, tools[name], sizes.get(name, ())) for name in listed]
    if folded:
        pooled = [size for name in folded for size in sizes.get(name, ())]
        rows.append(_row(OTHER, _sum(tools, folded), pooled))
    # One row carrying the totals and the tools, the shape infra.audit_plan_activity returns.
    return [{"totals": totals, "tools": rows}]


def _sum(tools: dict[str, dict[str, int]], names: Iterable[str]) -> dict[str, int]:
    """The counters of the named tools added together."""
    summed = dict.fromkeys(_COUNTED, 0)
    for name in names:
        for key, value in tools[name].items():
            summed[key] += value
    return summed


def _row(name: str, counted: dict[str, int], known: Iterable[int]) -> dict[str, object]:
    """One tool's row: every count an integer, so a zero reads as zero and never as null."""
    ordered = sorted(known)
    total = counted["bytes"]
    p95 = nearest_rank(ordered, 95, 100)
    return {
        "name": name,
        "calls": counted["calls"],
        "total_bytes": total,
        "mean_bytes": _round_divide(total, len(ordered)),
        "p95_bytes": int(p95) if p95 is not None else 0,
        "max_bytes": ordered[-1] if ordered else 0,
        "over_view_est": counted["over_view_est"],
        "errors": counted["errors"],
        "size_unknown": counted["size_unknown"],
        "unreadable": counted["unreadable"],
    }


def _round_divide(total: int, sized: int) -> int:
    """The mean in whole bytes over the sized results, rounded to nearest; none gives zero."""
    return (2 * total + sized) // (2 * sized) if sized else 0
