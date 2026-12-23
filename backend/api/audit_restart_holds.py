"""What a restart holds, by part: rendered size per kind of thread, plus item life.

A restart is the first call after a checkpoint. The checkpoint it delivers is
rendered by ``core.checkpoint_render.render_installed_checkpoint`` from stored
columns only, so this read calls the product renderers on those columns and
measures what the agent would receive -- never a copy of a renderer's rules,
and never the stored column size where rendering shrinks it (saved entries
collapse to one index line outside five fields).

Per kind of thread over installed checkpoints whose ``started_at`` is in the
window:

* **summary** -- the narrative section as rendered (its header plus
  ``raw_result``),
* **saved_entries** -- ``render_continuity_entries`` of the frozen snapshot,
* **plan_status** / **files_list** -- ``render_plan_status_snapshot`` /
  ``render_artifact_snapshot``,
* **kept_messages** -- the ``stored_message_pressure`` measure
  (``infra.audit_reads``, whose statement lives in ``infra.audit_stored_messages``)
  per checkpoint's ``through_seq``: messages after the boundary and up to the
  checkpoint's install -- the tail the restart actually carried, characters and
  characters/4 tokens, never the spans later checkpoints cut.
* **instructions_tokens** and **tool_definition_tokens** -- token estimates
  not from the checkpoint (every call carries them), labelled
  ``not_from_checkpoint`` and ``estimate``. Instructions are the restart
  Turn's ``context_manifests.entries_json[].prompt_tokens`` sum; tool
  definitions are ``context_usage.tool_def_tokens`` on the first terminal
  message after the boundary, which for claude-code and codex counts only the
  CORSIA MCP tools, and native threads carry no receipt at all -- null with a
  reason, never 0.

A NULL snapshot column counts under ``not_captured`` per part, a capture that
failed or text off its contract under ``unreadable`` -- never as 0 bytes. A
part with no measured values reads ``null`` with its reason beside it (the
``null_reasons``/``unavailable``/``not_captured``/``unreadable`` counts, or
``checkpoints`` 0), never 0; a measured zero -- a checkpoint that kept nothing
past its boundary -- reads 0.
Saved entries' life: per kind, the count, median, p90 and max of how many of
the thread's own installed checkpoints each entry revision rode
(``checkpoint_entry_search`` first/last generation) -- distribution stats,
never buckets, so no cut point of theirs is stated anywhere -- and buckets of
each active entry's ``reviewed_at`` age, with ``never_reviewed`` its own
bucket. Both read the scope's whole history -- all time, not the window. No
entry text and no entry ids leave this read.

Nothing here records, stores or indexes anything.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from bisect import bisect_left, bisect_right

from api.audit_agent_hours import THREAD_KIND_SQL
from api.audit_restart_attribution import _measure_instructions, _measure_tools
from core.checkpoint_render import CHECKPOINT_NARRATIVE_HEADER
from core.checkpoint_snapshot_render import (
    CAPTURE_FAILED_JSON, render_artifact_snapshot, render_plan_status_snapshot,
)
from core.continuity_render import (
    ContinuitySnapshotUnreadable, read_continuity_snapshot, render_continuity_entries,
)
from infra.audit_checkpoint_health import first_order_in_window
from infra.audit_reads import TIMEOUT_SECONDS, AuditReadError
from infra.audit_stored_messages import STORED_MESSAGES_UNTIL_SQL
from infra.queries import thread_available_sql

#: The tool-definition caveat this read states, carried on every row.
_TOOL_CAVEAT = (
    "estimate: CORSIA MCP tool definitions only, and only for claude-code and "
    "codex receipts; the harness's own schemas are not recorded"
)


_KIND_THREADS_SQL = (
    "SELECT t.id, " + THREAD_KIND_SQL + " AS kind FROM threads t "
    "WHERE t.user_id=? AND t.project_id=? AND " + thread_available_sql("t")
)

# Same window floor checkpoint_health uses: a generation_order floor stops the
# scan before the unindexed started_at filter, which then decides (both bounds
# on the stored naive-UTC text).
_WINDOW_CHECKPOINTS_SQL = (
    "WITH scoped_threads AS ("
    "  SELECT t.id FROM threads t WHERE t.user_id=? AND t.project_id=? "
    f"  AND {thread_available_sql('t')}"
    ") "
    "SELECT c.thread_id, c.source_harness, c.through_seq, c.installed_at, c.generation_order, "
    "c.raw_result, c.continuity_snapshot_json, c.artifact_snapshot_json, "
    "c.plan_status_snapshot_json "
    "FROM checkpoints c JOIN scoped_threads t ON t.id=c.thread_id "
    "WHERE c.status='installed' AND c.generation_order>=? "
    "AND julianday(c.started_at)>=julianday(?) "
    "AND julianday(c.started_at)<julianday(?) "
    "ORDER BY c.thread_id, c.generation_order"
)

#: The thread's next installed checkpoint, which ends this one's life for the
#: restart attribution reads. One seek on checkpoints_listing, one row.
_NEXT_INSTALL_SQL = (
    "SELECT installed_at FROM checkpoints WHERE thread_id=? "
    "AND generation_order>? AND status='installed' ORDER BY generation_order LIMIT 1"
)

#: Survival counts the thread's own installed checkpoints: how many of the
#: checkpoints a thread installed carry each entry revision between its first
#: and last indexed generation_order. The orders are a global AUTOINCREMENT
#: across threads (checkpoints.generation_order), so their difference counts
#: every thread's checkpoints between the two; ``_entry_lives`` counts inside
#: the thread instead. It reads the installed orders of each thread that has
#: indexed entries once, from the checkpoints_current index alone, and finds each
#: entry's range by bisection. SQLite does the ordering, inside the statement the
#: read's deadline can interrupt.
#: Counting in SQL per entry costs entries times checkpoints per life, which
#: passes the deadline where a few threads hold most of the history (#4470).
#: Both statements read the scope's whole history -- all time, not the window.
_INSTALLED_ORDERS_SQL = (
    "SELECT c.thread_id, c.generation_order "
    "FROM threads t CROSS JOIN checkpoints c ON c.thread_id=t.id "
    "WHERE t.user_id=? AND t.project_id=? AND " + thread_available_sql("t") + " "
    "AND EXISTS (SELECT 1 FROM checkpoint_entry_search s WHERE s.thread_id=t.id) "
    "AND c.status='installed' ORDER BY c.generation_order"
)
_ENTRY_SPANS_SQL = (
    "SELECT s.thread_id, s.first_generation_order, s.last_generation_order "
    "FROM checkpoint_entry_search s JOIN threads t ON t.id=s.thread_id "
    "WHERE t.user_id=? AND t.project_id=? AND " + thread_available_sql("t")
)

_REVIEWED_SQL = (
    "SELECT " + THREAD_KIND_SQL + " AS kind, "
    # Bucket cutoffs, what each band separates for the reader (EAS10): the
    # review-age bands are the repo's own time steps -- the audit reads' day
    # granularity, the 7-day staleness line audit_plan_activity already uses
    # for a plan's last activity, and the 30-day window analytics defaults to.
    # * never_reviewed: no checkpoint review has ever given a verdict; the
    #   rotating review queue's first offer.
    # * under_1d (<1): reviewed today -- fresh enough that the next review
    #   need not re-read it.
    # * 1_to_7d (<7): reviewed within the week -- inside the staleness line.
    # * 7_to_30d (<30): reviewed within the month but past the week.
    # * over_30d (30+): last reviewed beyond the month -- review debt.
    "CASE WHEN e.reviewed_at IS NULL THEN 'never_reviewed' "
    "WHEN julianday('now')-julianday(e.reviewed_at)<1 THEN 'under_1d' "
    "WHEN julianday('now')-julianday(e.reviewed_at)<7 THEN '1_to_7d' "
    "WHEN julianday('now')-julianday(e.reviewed_at)<30 THEN '7_to_30d' "
    "ELSE 'over_30d' END AS bucket, count(*) AS n "
    "FROM continuity_entries e JOIN threads t ON t.id=e.thread_id "
    "WHERE e.state='active' AND t.user_id=? AND t.project_id=? "
    "AND " + thread_available_sql("t") + " "
    "GROUP BY kind, bucket"
)


def _entry_lives(db: sqlite3.Connection, scope: tuple, kinds: dict[str, str]) -> dict[str, list[int]]:
    """Per kind, how many of its own thread's installed checkpoints each entry revision rode.

    One value per entry revision; ``_life_stats`` reports them as distribution
    stats, never as buckets, so no cut point of theirs is stated anywhere.
    """
    installed: dict[str, list[int]] = {}
    for thread_id, order in db.execute(_INSTALLED_ORDERS_SQL, scope):
        installed.setdefault(thread_id, []).append(order)
    lives: dict[str, list[int]] = {}
    for thread_id, first, last in db.execute(_ENTRY_SPANS_SQL, scope):
        orders = installed.get(thread_id, [])
        lives.setdefault(kinds[thread_id], []).append(bisect_right(orders, last) - bisect_left(orders, first))
    return lives


def _life_stats(values: list[int]) -> dict:
    """Count, median, p90 and max of the measured checkpoint lives.

    A kind with no indexed entry rows has no measured lives: count 0 with
    null median, p90 and max, the null-not-zero rule of ``_stats``.
    """
    stats = _stats(values)
    return {"count": len(values), "median": stats["median"],
            "p90": stats["p90"], "max": max(values) if values else None}


def _stats(values: list[int]) -> dict:
    """Median, p90 and total of the measured values; unmeasured reads null.

    A part with no measured values reads ``null``, never 0: a measured zero
    would report an unmeasured part as if it were that size. The reason sits
    beside it on the part -- ``null_reasons`` (tool definitions),
    ``unavailable`` (instructions), ``not_captured``/``unreadable`` (rendered
    parts), or ``checkpoints`` 0 when the kind had none in the window.
    """
    if not values:
        return {"median": None, "p90": None, "total": None}
    ordered = sorted(values)
    mid = len(ordered) // 2
    median = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) // 2
    p90 = ordered[min(len(ordered) - 1, max(0, math.ceil(0.9 * len(ordered)) - 1))]
    return {"median": median, "p90": p90, "total": sum(values)}


def _new_part() -> dict:
    return {
        "bytes": {"median": None, "p90": None, "total": None},
        "approx_tokens": {"median": None, "p90": None, "total": None},
        "not_captured": 0,
        "unreadable": 0,
    }


def _measure(part: dict, text: str) -> None:
    part["bytes"]["_values"] = part["bytes"].get("_values", [])
    part["approx_tokens"]["_values"] = part["approx_tokens"].get("_values", [])
    part["bytes"]["_values"].append(len(text.encode("utf-8")))
    part["approx_tokens"]["_values"].append(len(text) // 4)


def _measure_continuity(part: dict, snapshot_json: str | None) -> None:
    """Rendered saved entries; NULL never captured, off-contract unreadable.

    The renderer degrades behind a marker instead of raising, so the read
    classifies with the same shared reader first and renders only what passed.
    """
    if snapshot_json is None:
        part["not_captured"] += 1
        return
    try:
        read_continuity_snapshot(snapshot_json)
    except ContinuitySnapshotUnreadable:
        part["unreadable"] += 1
        return
    _measure(part, render_continuity_entries(snapshot_json))


def _measure_snapshot(part: dict, raw: str | None, renderer) -> None:
    """A frozen snapshot column rendered by the product's own renderer."""
    if raw is None or raw == CAPTURE_FAILED_JSON:
        part["not_captured"] += 1
        return
    try:
        json.loads(raw)
    except (TypeError, ValueError):
        part["unreadable"] += 1
        return
    _measure(part, renderer(raw))


def _measure_kept(part: dict, db: sqlite3.Connection, thread_id: str,
                  through_seq: int | None, installed_at: str | None) -> None:
    """Measure the carried tail after the boundary in seq insertion order.

    The tail ends at the first message created after the checkpoint's install.
    """
    if installed_at is None:
        # install() stamps every installed row; a missing stamp is a defect
        # to count, never a tail to guess.
        part["boundary_unavailable"] = part.get("boundary_unavailable", 0) + 1
        return
    count = chars = byte_count = 0
    for row in db.execute(
        STORED_MESSAGES_UNTIL_SQL,
        (installed_at, thread_id, through_seq if through_seq is not None else 0),
    ):
        if row["past"]:
            break
        count += 1
        chars += row["chars"]
        byte_count += row["bytes"]
    if not count:
        # The boundary covered everything: the zeros below are measured
        # values and record like any other value, beside the count.
        part["no_kept_messages"] = part.get("no_kept_messages", 0) + 1
    part["bytes"]["_values"] = part["bytes"].get("_values", [])
    part["approx_tokens"]["_values"] = part["approx_tokens"].get("_values", [])
    part["bytes"]["_values"].append(byte_count)
    part["approx_tokens"]["_values"].append(chars // 4)


def _new_acc() -> dict:
    return {
        "checkpoints": 0,
        "parts": {
            "summary": _new_part(),
            "saved_entries": _new_part(),
            "plan_status": _new_part(),
            "files_list": _new_part(),
            "kept_messages": _new_part(),
            "instructions_tokens": {"estimate": True, "not_from_checkpoint": True,
                                    "_values": [], "unavailable": 0},
            "tool_definition_tokens": {"estimate": True, "not_from_checkpoint": True,
                                       "caveat": _TOOL_CAVEAT, "_values": [],
                                       "null_reasons": {}},
        },
        "entry_survival": {},
        "reviewed_at_age": {},
    }


def _finish_acc(acc: dict) -> dict:
    for part in acc["parts"].values():
        if "_values" in part:  # a token-estimate part
            part["tokens"] = _stats(part.pop("_values"))
        else:  # a rendered-size part
            for key in ("bytes", "approx_tokens"):
                part[key] = _stats(part[key].pop("_values", []))
    return acc


def _bucket_rows(db: sqlite3.Connection, sql: str, scope: tuple) -> dict[str, dict[str, int]]:
    grouped: dict[str, dict[str, int]] = {}
    for row in db.execute(sql, (*scope,)):
        grouped.setdefault(str(row["kind"]), {})[str(row["bucket"])] = int(row["n"])
    return grouped


def read_restart_holds(db: sqlite3.Connection, user_id: str, project_id: str,
                       since: str, until: str, limit: int) -> list[dict]:
    """One row per kind of thread: rendered restart size by part, and item life.

    Kinds come from the one classifier every audit read uses
    (``THREAD_KIND_SQL``, the thread-kind arm of ``api.audit_kinds.KIND_CASE``;
    KIND_CASE itself classifies usage rows by source, and this read counts
    checkpoints, so it takes the same arm directly -- never a second kind
    list). The window floor and the deadline are the audit reads' own.
    """
    deadline = time.monotonic() + TIMEOUT_SECONDS
    scope = (user_id, project_id)
    kinds = {str(row["id"]): str(row["kind"])
             for row in db.execute(_KIND_THREADS_SQL, scope)}
    accs = {kind: _new_acc() for kind in set(kinds.values())}
    floor = first_order_in_window(db, since)
    for cp in db.execute(_WINDOW_CHECKPOINTS_SQL,
                         (*scope, floor, since, until)).fetchall():
        if time.monotonic() >= deadline:
            raise AuditReadError("timeout", "Audit read timed out; narrow the window.")
        acc = accs[kinds[cp["thread_id"]]]
        acc["checkpoints"] += 1
        parts = acc["parts"]
        if cp["raw_result"] is None:
            parts["summary"]["not_captured"] += 1
        else:
            _measure(parts["summary"], CHECKPOINT_NARRATIVE_HEADER + cp["raw_result"])
        _measure_continuity(parts["saved_entries"], cp["continuity_snapshot_json"])
        _measure_snapshot(parts["files_list"], cp["artifact_snapshot_json"],
                          render_artifact_snapshot)
        _measure_snapshot(parts["plan_status"], cp["plan_status_snapshot_json"],
                          render_plan_status_snapshot)
        _measure_kept(parts["kept_messages"], db, cp["thread_id"], cp["through_seq"],
                      cp["installed_at"])
        next_cp = db.execute(
            _NEXT_INSTALL_SQL, (cp["thread_id"], cp["generation_order"])).fetchone()
        next_install = next_cp["installed_at"] if next_cp else None
        _measure_instructions(parts["instructions_tokens"], db, cp["thread_id"],
                              cp["installed_at"], next_install)
        _measure_tools(parts["tool_definition_tokens"], db, str(cp["source_harness"]),
                       cp["thread_id"], cp["through_seq"], next_install)
    lives = _entry_lives(db, scope, kinds)
    accs_reviewed = _bucket_rows(db, _REVIEWED_SQL, scope)
    rows = []
    for kind, acc in sorted(accs.items()):
        acc["entry_survival"] = _life_stats(lives.get(kind, []))
        acc["reviewed_at_age"] = accs_reviewed.get(kind, {})
        rows.append({"kind": kind, **_finish_acc(acc)})
    return rows