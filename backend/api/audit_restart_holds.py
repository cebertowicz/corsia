"""What a restart holds, by part, and how old its saved entries are.

A restart is the first call after a checkpoint. How big each part of an
installed checkpoint is was worked out once, just after it was installed
(``core.checkpoint_sizes``), and saved as numbers beside it. This read looks
those rows up by install time, so its cost follows the window and it never
opens a checkpoint's own text.

Per kind of thread it gives every part twice: over ``all`` checkpoints in the
window, and over the ``latest`` one of each chat, the basis for comparing weeks.
Instructions and tool definitions are not in a checkpoint, so they are not here:
finding them walks each chat's turns and messages, which on a busy install takes
longer than an audit read may.

A part with no measured value reads null and never 0, with the count of why
beside it. An installed checkpoint whose sizes were never saved counts under
``not_saved``, and a chat whose last one in the window is such a checkpoint is
left out of ``latest``.
No entry text and no entry ids are stored or returned.
"""

from __future__ import annotations

import math
import sqlite3
from collections import Counter
from collections.abc import Iterable
from datetime import datetime

from api.audit_agent_hours import THREAD_KIND_SQL, THREAD_KINDS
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

#: CROSS JOIN starts from the window's rows, so only their chats are looked up,
#: not every chat in the project. Another project's rows, and those of a chat
#: this read may not show, drop out here.
_SAVED_SQL = (
    "SELECT s.generation_order,s.thread_id,s.sizes_json," + THREAD_KIND_SQL + " AS kind "
    "FROM checkpoint_sizes s CROSS JOIN threads t ON t.id=s.thread_id "
    "WHERE s.installed_at>=? AND s.installed_at<? AND t.user_id=? AND t.project_id=? "
    "AND " + thread_available_sql("t") + " ORDER BY s.generation_order"
)
#: When the first saved install happened; nothing before it can be counted.
COUNTS_FROM_SQL = "SELECT installed_at FROM checkpoint_sizes ORDER BY installed_at LIMIT 1"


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


def read_restart_holds(db: sqlite3.Connection, user_id: str, project_id: str,
                       since: str, until: str, limit: int) -> list[dict]:
    """One row per kind of thread, over checkpoints installed in the window.

    Kinds come from the one classifier every audit read uses (``THREAD_KIND_SQL``).
    """
    # Install times are stored as naive UTC text, and the index compares text.
    since, until = (datetime.fromisoformat(at).replace(tzinfo=None).isoformat() for at in (since, until))
    first = db.execute(COUNTS_FROM_SQL).fetchone()
    saves: dict[str, dict[int, dict]] = {}
    latest: dict[str, dict[str, int]] = {}
    not_saved: Counter[str] = Counter()
    for order, thread_id, sizes_json, kind in db.execute(_SAVED_SQL, (since, until, user_id, project_id)):
        if sizes_json is None:
            not_saved[kind] += 1
            latest.setdefault(kind, {}).pop(thread_id, None)  # never an older one in its place
            continue
        saves.setdefault(kind, {})[order] = unpack(sizes_json)
        latest.setdefault(kind, {})[thread_id] = order
    rows = []
    for kind in THREAD_KINDS:
        row = {
            "kind": kind, "checkpoints": len(saves.get(kind, {})),
            "not_saved": not_saved[kind] if first else None,
            "counts_from": first["installed_at"] if first else None,
        }
        if kind in saves:
            row |= {
                "columns": _COLUMNS,
                "all": _summarize(saves[kind].values()),
                "latest": {"chats": len(latest[kind]),
                           **_summarize(saves[kind][order] for order in latest[kind].values())},
            }
        rows.append(row)
    return rows
