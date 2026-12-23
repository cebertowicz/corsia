"""The checkpoint_health audit metric: its statement, its window floor and its rows.

infra.audit_reads owns the metric registry, the caller's scope, the read deadline
and the refusal categories; this module owns what the metric counts. Its SQL calls
``usage_limit_refusal``, which infra.audit_reads registers on every audit read.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta, datetime

from infra.queries import thread_available_sql

LIMIT_REFUSAL_MAX_CHARS = 1000
# started_at sits after the large text columns of a checkpoint row, so reading it
# walks the row's overflow pages, and no index covers it: filtering every
# checkpoint on it reads the whole table's bytes. Everything else this read needs
# is in checkpoints_current and checkpoints_listing, so it goes by
# generation_order (AUTOINCREMENT: a thread's later checkpoint has a higher one)
# and reads started_at only for rows from the window's first checkpoint on.
# - recovered: a failed row with a later installed row on its thread. The latest
#   install is looked up only for threads with a failure in the window, once a
#   thread (never once a row), so this read grows with the window, not with the
#   project's whole history of threads.
# - zero_entry: an installed row whose continuity snapshot is an empty JSON list
#   (NULL reads as empty, as read_continuity_snapshot does); a snapshot that is
#   not a JSON list is unreadable, never zero.
# - limit_refusal: an installed row whose installed text (raw_result) is a
#   provider usage-limit refusal, by the canonical classifier. A refusal is a
#   short provider line, so only a text of at most LIMIT_REFUSAL_MAX_CHARS is
#   classified: that bounds the per-row cost and keeps a long narrative that
#   merely discusses billing or quotas from matching the classifier's keywords.
#
# Both of those tests name a long text, and a checkpoint row's four large text
# columns sit on overflow pages: reading a row's text, not counting its rows, is
# what a long window pays for. Two things keep that load off this read, and both
# are needed; each alone leaves most of the cost in place.
#
# 1. Each test is guarded by octet_length(), which SQLite answers from the row's
#    stored size. The guard must wrap the test in a CASE: SQLite evaluates both
#    sides of an AND, so "octet_length(x)<=N AND length(x)<=M" still loads x,
#    while a CASE skips the branch it does not need.
# 2. The tests run in ``classified``, a MATERIALIZED block below the grouping.
#    A GROUP BY in the block that names a text column costs that column's whole
#    contents however it is guarded, because grouping drops SQLite's
#    length-only decode for it; the same column in a block without a GROUP BY is
#    answered from the stored size. Classifying each row first, then grouping the
#    small per-row results, keeps the texts unread. A MATERIALIZED block cannot
#    be merged into its parent the way a plain subquery is.
#: The longest continuity snapshot that can still hold no entries. The only writer
#: of continuity_snapshot_json (infra.continuity_staging.merge_staged_edits, on
#: install) serializes with json.dumps(..., separators=(",",":")), so an empty list
#: is exactly "[]" — two bytes. This bound leaves room for a differently formatted
#: empty list and stays far below the smallest real snapshot, so a longer text is
#: never an empty list and its bytes are never loaded.
EMPTY_SNAPSHOT_MAX_BYTES = 16
_ZERO_ENTRY_SQL = (
    "CASE WHEN c.continuity_snapshot_json IS NULL THEN 1 "
    "WHEN octet_length(c.continuity_snapshot_json)<=? THEN CASE "
    "WHEN json_valid(c.continuity_snapshot_json) "
    "THEN json_type(c.continuity_snapshot_json)='array' "
    "AND json_array_length(c.continuity_snapshot_json)=0 ELSE 0 END ELSE 0 END"
)
# A UTF-8 character is at most four bytes, so a text longer than four times
# LIMIT_REFUSAL_MAX_CHARS cannot satisfy length()<=?: the guard is exact, and it
# keeps a long narrative off the row's overflow pages.
_LIMIT_REFUSAL_SQL = (
    "CASE WHEN octet_length(c.raw_result)<=4*? THEN CASE "
    "WHEN length(c.raw_result)<=? "
    "THEN usage_limit_refusal(c.writer_harness,c.raw_result) ELSE 0 END ELSE 0 END"
)
_CHECKPOINT_HEALTH_SQL = (
    "WITH scoped_threads AS ("
    "  SELECT t.id FROM threads t WHERE t.user_id=? AND t.project_id=? "
    f"  AND {thread_available_sql('t')}"
    "), classified AS MATERIALIZED ("
    "  SELECT c.thread_id AS thread_id, c.generation_order AS generation_order, "
    "  c.trigger AS trigger, c.status AS status, c.mode AS mode, "
    f"  CASE WHEN c.status='installed' THEN {_ZERO_ENTRY_SQL} ELSE 0 END AS zero_entry, "
    f"  CASE WHEN c.status='installed' THEN {_LIMIT_REFUSAL_SQL} ELSE 0 END AS limit_refusal "
    "  FROM checkpoints c JOIN scoped_threads t ON t.id=c.thread_id "
    "  WHERE c.generation_order>=? "
    "  AND julianday(c.started_at)>=julianday(?) "
    "  AND julianday(c.started_at)<julianday(?)"
    "), latest_installed AS ("
    "  SELECT later.thread_id, max(later.generation_order) AS generation_order "
    "  FROM checkpoints later WHERE later.status='installed' AND later.thread_id IN "
    "  (SELECT thread_id FROM classified WHERE status='failed') GROUP BY later.thread_id"
    ") "
    "SELECT trigger, status, mode, count(*) AS n, "
    "coalesce(sum(status='failed' "
    "AND classified.generation_order<latest_installed.generation_order),0) AS recovered, "
    "coalesce(sum(zero_entry),0) AS zero_entry, "
    "coalesce(sum(limit_refusal),0) AS limit_refusal "
    "FROM classified LEFT JOIN latest_installed "
    "ON latest_installed.thread_id=classified.thread_id "
    "GROUP BY trigger,status,mode ORDER BY trigger,status,mode LIMIT ?"
)


def first_order_in_window(db: sqlite3.Connection, since: str) -> int:
    """The lowest generation_order that can start at or after ``since``.

    Binary search over generation_order on the stored started_at text (naive UTC
    ISO). It stops a day early so a started_at a little out of order, or in
    another ISO form, still lands inside; the query's julianday() bounds decide.
    """
    floor = (datetime.fromisoformat(since) - timedelta(days=1)).replace(tzinfo=None).isoformat()
    # Apart, each end is one seek; both in one SELECT scan every checkpoint.
    low, high = db.execute(
        "SELECT (SELECT min(generation_order) FROM checkpoints), (SELECT max(generation_order) FROM checkpoints)"
    ).fetchone()
    if low is None:
        return 0
    while low < high:
        mid = (low + high) // 2
        probe = db.execute(
            "SELECT started_at FROM checkpoints WHERE generation_order>=? "
            "ORDER BY generation_order LIMIT 1", (mid,),
        ).fetchone()
        if probe is None or probe[0] >= floor:
            high = mid
        else:
            low = mid + 1
    return low


def checkpoint_health(db: sqlite3.Connection, user_id: str, project_id: str, since: str,
                      until: str, max_rows: int) -> list[dict]:
    """The metric's rows for one caller's project over one window, one past its limit.

    ``max_rows`` is the caller's fixed row limit plus one, so the caller can tell a
    full result from a window too wide to report.
    """
    cursor = db.execute(
        _CHECKPOINT_HEALTH_SQL,
        (user_id, project_id, EMPTY_SNAPSHOT_MAX_BYTES, LIMIT_REFUSAL_MAX_CHARS,
         LIMIT_REFUSAL_MAX_CHARS, first_order_in_window(db, since), since, until, max_rows),
    )
    result = [dict(row) for row in cursor.fetchall()]
    for row in result:
        row["unrecovered"] = row["n"] - (row["recovered"] or 0) if row["status"] == "failed" else 0
        if row["status"] != "installed":
            del row["zero_entry"], row["limit_refusal"]
    return result