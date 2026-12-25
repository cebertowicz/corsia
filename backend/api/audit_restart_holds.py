"""What a restart holds, by part, and how old its saved entries are.

A restart is the first call after a checkpoint. How big each part of an
installed checkpoint is was worked out once, just after it was installed
(``core.checkpoint_sizes``), and saved as numbers beside it. This read looks
those rows up by install time, so its cost follows the window and it never
opens a checkpoint's own text.

Per kind of thread it gives every part twice: over ``all`` checkpoints in the
window, and over the ``latest`` one of each chat, the basis for comparing weeks
and for each part's share of a restart. Instructions and tool definitions are
not in a checkpoint; they are estimates read from the chat's first turn after
its latest checkpoint, and only there, because finding them walks the chat's
turns and messages.

A part with no measured value reads null and never 0, with the count of why
beside it. An installed checkpoint with no saved row counts under ``not_saved``.
No entry text and no entry ids are stored or returned.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from collections import Counter
from collections.abc import Iterable
from datetime import datetime, timedelta

from api.audit_agent_hours import THREAD_KIND_SQL
from api.audit_restart_attribution import _measure_instructions, _measure_tools
from infra.audit_reads import TIMEOUT_SECONDS
from infra.checkpoint_sizes import AGE_BANDS, FilesSize, KindSizes, unpack
from infra.queries import thread_available_sql

#: The order of the numbers in each list below, returned with every row.
_COLUMNS = {
    "parts": ["median_bytes", "p90_bytes", "total_bytes", "total_approx_tokens"],
    "counts": ["median", "p90", "total"],
    "entries": ["count", "bytes", "never_reviewed",
                *(name for band in AGE_BANDS for name in (band, f"{band}_bytes")),
                "carried_median", "carried_p90", "carried_max"],
}

_KIND_THREADS_SQL = (
    "SELECT t.id, " + THREAD_KIND_SQL + " AS kind FROM threads t "
    "WHERE t.user_id=? AND t.project_id=? AND " + thread_available_sql("t")
)
_SAVED_SQL = (
    "SELECT generation_order,thread_id,installed_at,sizes_json FROM checkpoint_sizes "
    "WHERE installed_at>=? AND installed_at<? ORDER BY generation_order"
)
_COUNTS_FROM_SQL = "SELECT installed_at,generation_order FROM checkpoint_sizes ORDER BY installed_at LIMIT 1"
#: These columns come before a checkpoint's large text, so reading them opens
#: only the row's first page.
_CHECKPOINT_SQL = "SELECT source_harness,through_seq FROM checkpoints WHERE generation_order=?"
#: The next installed checkpoint ends this one's life for the two estimates. Its
#: time comes from its size row; only one that was never saved is read itself.
_NEXT_INSTALL_SQL = (
    "SELECT coalesce((SELECT s.installed_at FROM checkpoint_sizes s "
    "WHERE s.generation_order=c.generation_order), c.installed_at) FROM checkpoints c "
    "WHERE c.thread_id=? AND c.generation_order>? AND c.status='installed' "
    "ORDER BY c.generation_order LIMIT 1"
)

#: Looks for unsaved checkpoints from this much before the window: a checkpoint
#: is numbered when it starts and can install after a later-numbered one.
_ORDER_SLACK = timedelta(days=1)
_ORDER_FLOOR_SQL = (
    "SELECT generation_order FROM checkpoint_sizes WHERE installed_at<? ORDER BY installed_at DESC LIMIT 1"
)
#: Checkpoints with no size row, found in two indexes alone; only those few
#: checkpoints are then read. MATERIALIZED keeps that order: tested first, the
#: status and install time would open every checkpoint in the range.
_NOT_SAVED_SQL = (
    "WITH unsaved AS MATERIALIZED ("
    "  SELECT c.generation_order AS o FROM json_each(?) t "
    "  CROSS JOIN checkpoints c ON c.thread_id=t.value AND c.generation_order>=? "
    "  LEFT JOIN checkpoint_sizes s ON s.generation_order=c.generation_order "
    "  WHERE s.generation_order IS NULL"
    ") SELECT c.thread_id FROM unsaved CROSS JOIN checkpoints c ON c.generation_order=unsaved.o "
    "WHERE c.status='installed' AND c.installed_at>=? AND c.installed_at<?"
)
#: Chats per statement of that count, so the time left is checked between them.
_CHATS_PER_COUNT = 500
#: The count may start another batch until this share of the read's time is gone.
#: Past it the sizes are returned without the count.
_COUNT_TIME_SHARE = 0.7


def _stats(values: list[int]) -> list[int | None]:
    """Median, p90 and total; all null when nothing was measured."""
    if not values:
        return [None, None, None]
    ordered = sorted(values)
    mid = len(ordered) // 2
    median = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) // 2
    p90 = ordered[max(0, math.ceil(0.9 * len(ordered)) - 1)]
    return [median, p90, sum(ordered)]


def _part_sizes(saved: dict) -> dict[str, int | str]:
    """One checkpoint's parts in bytes, or the word for a part with no size."""
    files, entries = saved["files"], saved["entries"]
    return {
        "summary": saved["summary"],
        "saved_entries": entries if isinstance(entries, str) else (
            saved["headings"] + sum(kind.bytes for kind in entries.values())),
        "plan_status": saved["plan"],
        "files_list": files.bytes if isinstance(files, FilesSize) else files,
        "kept_messages_stored": saved["kept"].stored_bytes,
    }


def _entry_row(rows: list[KindSizes]) -> list[int | None]:
    """One kind of entry over several checkpoints, in ``_COLUMNS["entries"]`` order."""
    carried = [number for row in rows for number in row.carried]
    median, p90, _ = _stats(carried)
    return [
        sum(row.held for row in rows), sum(row.bytes for row in rows),
        sum(row.never_reviewed for row in rows),
        *(sum(column) for column in zip(*(row.bands for row in rows))),
        median, p90, max(carried, default=None),
    ]


def _summarize(saves: Iterable[dict]) -> dict:
    """Every part and kind of entry over these checkpoints."""
    sizes: dict[str, list[int]] = {}
    gaps: dict[str, Counter[str]] = {}
    counts: dict[str, list[int]] = {"kept_messages": [], "files_shown": [], "files_left_out": []}
    entries: dict[str, list[KindSizes]] = {}
    for saved in saves:
        for part, size in _part_sizes(saved).items():
            values = sizes.setdefault(part, [])
            if isinstance(size, str):
                gaps.setdefault(part, Counter())[size] += 1
            else:
                values.append(size)
        counts["kept_messages"].append(saved["kept"].messages)
        if isinstance(saved["files"], FilesSize):
            counts["files_shown"].append(saved["files"].shown)
            counts["files_left_out"].append(saved["files"].left_out)
        if isinstance(saved["entries"], dict):
            for kind, row in saved["entries"].items():
                entries.setdefault(kind, []).append(row)
    parts = {part: _stats(values) for part, values in sizes.items()}
    return {
        "parts": {part: [*stats, None if stats[2] is None else stats[2] // 4]
                  for part, stats in parts.items()},
        "no_size": gaps,
        "counts": {name: _stats(values) for name, values in counts.items()},
        "entries": {kind: _entry_row(rows) for kind, rows in sorted(entries.items())},
    }


def _estimates(db: sqlite3.Connection, latest: dict[str, int], installed: dict[int, str]) -> dict:
    """Instruction and tool-definition tokens of each chat's first turn after its latest checkpoint."""
    found: dict[str, list[int]] = {"instructions": [], "tool_definitions": []}
    missing: dict[str, Counter[str]] = {name: Counter() for name in found}
    for thread_id, order in latest.items():
        checkpoint = db.execute(_CHECKPOINT_SQL, (order,)).fetchone()
        after = db.execute(_NEXT_INSTALL_SQL, (thread_id, order)).fetchone()
        next_install = after[0] if after else None
        measured = {
            "instructions": _measure_instructions(db, thread_id, installed[order], next_install),
            "tool_definitions": _measure_tools(
                db, checkpoint["source_harness"], thread_id, checkpoint["through_seq"], next_install),
        }
        for name, value in measured.items():
            if isinstance(value, str):
                missing[name][value] += 1
            else:
                found[name].append(value)
    return {name: {"tokens": _stats(values), "chats_measured": len(values), "not_measured": missing[name]}
            for name, values in found.items()}


def _not_saved(db: sqlite3.Connection, kinds: dict[str, str], since: str, until: str,
               first_order: int, stop_at: float) -> Counter[str] | None:
    """Per kind, installed checkpoints in the window with no size row; None when time ran out."""
    before = (datetime.fromisoformat(since) - _ORDER_SLACK).isoformat()
    row = db.execute(_ORDER_FLOOR_SQL, (before,)).fetchone()
    floor = row[0] if row else first_order
    chats = list(kinds)
    counted: Counter[str] = Counter()
    for start in range(0, len(chats), _CHATS_PER_COUNT):
        if time.monotonic() >= stop_at:
            return None
        batch = json.dumps(chats[start:start + _CHATS_PER_COUNT])
        counted.update(kinds[row[0]] for row in db.execute(_NOT_SAVED_SQL, (batch, floor, since, until)))
    return counted


def read_restart_holds(db: sqlite3.Connection, user_id: str, project_id: str,
                       since: str, until: str, limit: int) -> list[dict]:
    """One row per kind of thread, over checkpoints installed in the window.

    Kinds come from the one classifier every audit read uses (``THREAD_KIND_SQL``).
    """
    stop_counting = time.monotonic() + TIMEOUT_SECONDS * _COUNT_TIME_SHARE
    # Install times are stored as naive UTC text, and the index compares text.
    since, until = (datetime.fromisoformat(at).replace(tzinfo=None).isoformat() for at in (since, until))
    kinds = {str(row["id"]): str(row["kind"])
             for row in db.execute(_KIND_THREADS_SQL, (user_id, project_id))}
    first = db.execute(_COUNTS_FROM_SQL).fetchone()
    saves: dict[str, dict[int, dict]] = {}
    installed: dict[int, str] = {}
    latest: dict[str, dict[str, int]] = {}
    for order, thread_id, installed_at, sizes_json in db.execute(_SAVED_SQL, (since, until)):
        kind = kinds.get(thread_id)
        if kind is None:  # another project's, or a chat this read may not show
            continue
        saves.setdefault(kind, {})[order] = unpack(sizes_json)
        installed[order] = installed_at
        latest.setdefault(kind, {})[thread_id] = order
    estimates = {kind: _estimates(db, chats, installed) for kind, chats in latest.items()}
    # Last, so that running out of time costs only this count.
    missing = None if first is None else _not_saved(
        db, kinds, since, until, first["generation_order"], stop_counting)
    rows = []
    for kind in sorted(set(kinds.values())):
        row = {
            "kind": kind, "checkpoints": len(saves.get(kind, {})),
            "not_saved": None if missing is None else missing[kind],
            "counts_from": first["installed_at"] if first else None,
        }
        if kind in saves:
            row |= {
                "columns": _COLUMNS,
                "all": _summarize(saves[kind].values()),
                "latest": {"chats": len(latest[kind]),
                           **_summarize(saves[kind][order] for order in latest[kind].values()),
                           "estimates_not_from_checkpoint": estimates[kind]},
            }
        rows.append(row)
    return rows
