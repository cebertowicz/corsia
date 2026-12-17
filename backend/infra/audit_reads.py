"""Fixed, caller-owned read-only audit metrics over the state database."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Callable, Mapping
from contextlib import closing
from datetime import datetime, timedelta, timezone
from core.measurement_token_contract import priceable_usage_predicate
from host_access.failure_reasons import safe_rejection
from infra.checkpoint_queries import current_installed_through_seq
from infra.config import DB_PATH
from infra.product_events import emit_product_event
from infra.queries import thread_available_sql
from infra.sqlite_deadline import stop_at
from llm.error_cause import harness_cause_kind
from infra.audit_plan_activity import plan_activity
from infra.audit_limit_stops import limit_stops
from infra.audit_set_aside import set_aside

AUDIT_METRICS = (
    "checkpoint_health", "lease_reviews", "plan_activity", "seat_usage", "stored_message_pressure",
    "agent_hours", "agent_day_levels", "usage_by_kind", "review_rounds", "tool_results",
    "cache_gaps",
    "limit_stops", "set_aside"
)
MAX_WINDOW = timedelta(days=7)
#: Metrics read by their own module from (db, caller user, since, until).
_WINDOWED_READERS = {
    "plan_activity": plan_activity,
    # Accounts belong to the install, not to a user or project.
    "limit_stops": lambda db, _user_id, since, until: limit_stops(db, since, until),
    # Set-aside rows carry no user or project: counts only, and only code-named kinds by name.
    "set_aside": lambda db, _user_id, since, until: set_aside(db, since, until),
}
#: Metrics whose rows come from a reader the caller supplies. The hours metrics take the
#: metric name and both scopes; the rest take the caller's user alone.
_HOURS_READER_METRICS = ("agent_hours", "agent_day_levels")
_READER_METRICS = _HOURS_READER_METRICS + ("usage_by_kind", "review_rounds", "tool_results",
                                           "cache_gaps")
MAX_ROWS = 50
TOP_PRESSURE_ROWS = 10
MAX_BYTES = 16 * 1024
TIMEOUT_SECONDS = 1.5
LIMIT_REFUSAL_MAX_CHARS = 1000
#: Metrics scoped to the caller's user: neither the install nor one project.
_CALLER_USER_METRICS = {"seat_usage", "plan_activity", "agent_hours", "agent_day_levels",
                        "usage_by_kind", "review_rounds", "tool_results", "cache_gaps"}


class AuditReadError(Exception):
    """A safe, categorized audit refusal."""

    def __init__(self, category: str, detail: str) -> None:
        super().__init__(detail)
        self.category = category
        self.detail = detail


def _utc(value: str | None) -> datetime:
    if not isinstance(value, str):
        raise AuditReadError("invalid_window", "Supply UTC since and until timestamps.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AuditReadError("invalid_window", "Use ISO 8601 UTC timestamps.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise AuditReadError("invalid_window", "Use ISO 8601 UTC timestamps.")
    return parsed.astimezone(timezone.utc)


def _window(metric: str, since: str | None, until: str | None) -> tuple[str | None, str | None]:
    if metric == "stored_message_pressure" and since is None and until is None:
        return None, None
    start, end = _utc(since), _utc(until)
    if start >= end or end - start > MAX_WINDOW:
        raise AuditReadError("invalid_window", "Use a positive window of no more than seven days.")
    if metric == "agent_day_levels" and any(d.hour or d.minute or d.second or d.microsecond for d in (start, end)):
        raise AuditReadError("invalid_window", "Use UTC midnight for both bounds, for example 2026-01-01T00:00:00Z.")
    if metric in ("agent_hours", "usage_by_kind") and any(d.minute or d.second or d.microsecond for d in (start, end)):
        raise AuditReadError("invalid_window", "Use whole UTC hours, for example 2026-01-01T00:00:00Z.")
    return start.isoformat(), end.isoformat()


def _timeout_error(metric: str, since: str | None) -> AuditReadError:
    if metric == "stored_message_pressure":
        detail = (
            "Audit read timed out; supply since and until to rank recently updated threads."
            if since is None else "Audit read timed out; narrow the activity window."
        )
    elif metric in ("agent_hours", "agent_day_levels", "usage_by_kind"):
        detail = ("Audit read timed out; narrow the window, or retry in a few minutes: "
                  "this read uses the hourly usage summary, which may still be catching up.")
    else:
        detail = "Audit read timed out; narrow the window."
    return AuditReadError("timeout", detail)


def _seat_usage_cursor(
    db: sqlite3.Connection, user_id: str, since: str | None, until: str | None
) -> sqlite3.Cursor:
    # _window requires both bounds for this metric.
    assert since is not None and until is not None
    # Subscription accounts are shared across projects, so scope is the
    # user only and archived threads still count. Token sums follow
    # Measurement's priceable-token contract so both readers agree; calls
    # counts every row and excluded_calls the rows that contract drops, so a
    # meter gap from unpriceable rows stays visible. Unattributed rows split
    # by harness, since each harness bills a different vendor's meter.
    # llm_usage.created_at is naive UTC ISO text; compare as text for its index.
    since_text = datetime.fromisoformat(since).replace(tzinfo=None).isoformat()
    until_text = datetime.fromisoformat(until).replace(tzinfo=None).isoformat()
    return db.execute(
        "SELECT r.account_id, a.name AS account_name, r.harness, "
        "count(*) AS calls, sum(1-r.priced) AS excluded_calls, "
        "coalesce(sum(r.priced*r.prompt_tokens),0) AS prompt, "
        "coalesce(sum(r.priced*r.completion_tokens),0) AS completion, "
        "coalesce(sum(r.priced*r.cache_creation_tokens),0) AS cache_write, "
        "coalesce(sum(r.priced*r.cache_read_tokens),0) AS cache_read, "
        "coalesce(sum(r.priced*r.total_tokens),0) AS total "
        "FROM (SELECT u.vendor_account_id AS account_id, "
        "CASE WHEN u.vendor_account_id IS NULL "
        "THEN substr(u.model,1,instr(u.model,'/')-1) END AS harness, "
        f"CASE WHEN {priceable_usage_predicate('u')} THEN 1 ELSE 0 END AS priced, "
        "u.prompt_tokens, u.completion_tokens, u.cache_creation_tokens, "
        "u.cache_read_tokens, u.total_tokens "
        "FROM llm_usage u JOIN threads t ON t.id=u.thread_id "
        "WHERE t.user_id=? AND u.created_at>=? AND u.created_at<? "
        "AND (u.vendor_account_id IS NOT NULL "
        "OR substr(u.model,1,12)='claude-code/' OR substr(u.model,1,6)='codex/')) r "
        "LEFT JOIN vendor_accounts a ON a.id=r.account_id "
        "GROUP BY r.account_id, r.harness ORDER BY r.account_id, r.harness LIMIT ?",
        (user_id, since_text, until_text, MAX_ROWS + 1),
    )


# started_at sits after the large text columns of a checkpoint row, so reading it
# walks the row's overflow pages, and no index covers it: filtering every
# checkpoint on it reads the whole table's bytes. Everything else this read needs
# is in checkpoints_current and checkpoints_listing, so it goes by
# generation_order (AUTOINCREMENT: a thread's later checkpoint has a higher one)
# and reads started_at only for rows from the window's first checkpoint on.
# - recovered: a failed row with a later installed row on its thread.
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
    "), latest_installed AS ("
    "  SELECT later.thread_id, max(later.generation_order) AS generation_order "
    "  FROM checkpoints later JOIN scoped_threads t ON t.id=later.thread_id "
    "  WHERE later.status='installed' GROUP BY later.thread_id"
    f"), classified AS MATERIALIZED ("
    "  SELECT c.trigger AS trigger, c.status AS status, c.mode AS mode, "
    "  (c.status='failed' AND c.generation_order<latest_installed.generation_order) "
    "  AS recovered, "
    f"  CASE WHEN c.status='installed' THEN {_ZERO_ENTRY_SQL} ELSE 0 END AS zero_entry, "
    f"  CASE WHEN c.status='installed' THEN {_LIMIT_REFUSAL_SQL} ELSE 0 END AS limit_refusal "
    "  FROM checkpoints c JOIN scoped_threads t ON t.id=c.thread_id "
    "  LEFT JOIN latest_installed ON latest_installed.thread_id=c.thread_id "
    "  WHERE c.generation_order>=? "
    "  AND julianday(c.started_at)>=julianday(?) "
    "  AND julianday(c.started_at)<julianday(?)"
    ") "
    "SELECT trigger, status, mode, count(*) AS n, "
    "coalesce(sum(recovered),0) AS recovered, "
    "coalesce(sum(zero_entry),0) AS zero_entry, "
    "coalesce(sum(limit_refusal),0) AS limit_refusal "
    "FROM classified "
    "GROUP BY trigger,status,mode ORDER BY trigger,status,mode LIMIT ?"
)


def _first_order_in_window(db: sqlite3.Connection, since: str) -> int:
    """The lowest generation_order that can start at or after ``since``.

    Binary search over generation_order on the stored started_at text (naive UTC
    ISO). It stops a day early so a started_at a little out of order, or in
    another ISO form, still lands inside; the query's julianday() bounds decide.
    """
    floor = (datetime.fromisoformat(since) - timedelta(days=1)).replace(tzinfo=None).isoformat()
    low, high = db.execute("SELECT min(generation_order), max(generation_order) FROM checkpoints").fetchone()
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


def _query(db: sqlite3.Connection, metric: str, user_id: str, project_id: str,
           since: str | None, until: str | None, deadline: float) -> list[dict]:
    scope = (user_id, project_id)
    if metric == "checkpoint_health":
        # _window requires both bounds for this metric.
        assert since is not None and until is not None
        cursor = db.execute(
            _CHECKPOINT_HEALTH_SQL,
            (*scope, EMPTY_SNAPSHOT_MAX_BYTES, LIMIT_REFUSAL_MAX_CHARS, LIMIT_REFUSAL_MAX_CHARS,
             _first_order_in_window(db, since), since, until, MAX_ROWS + 1),
        )
    elif metric == "seat_usage":
        cursor = _seat_usage_cursor(db, user_id, since, until)
    elif metric == "lease_reviews":
        cursor = db.execute(
            "SELECT l.state, CASE WHEN l.state='rejected' THEN "
            "safe_rejection_category(CASE WHEN json_valid(l.application_review_result) "
            "THEN json_extract(l.application_review_result,'$.reason_category') "
            "ELSE NULL END) ELSE NULL END AS reason_category, count(*) AS n "
            "FROM host_access_leases l JOIN threads t ON t.id=l.root_thread_id "
            "WHERE t.user_id=? AND t.project_id=? AND l.user_id=? "
            f"AND {thread_available_sql('t')} "
            "AND julianday(l.created_at)>=julianday(?) "
            "AND julianday(l.created_at)<julianday(?) "
            "GROUP BY l.state,reason_category ORDER BY l.state,reason_category LIMIT ?",
            (*scope, user_id, since, until, MAX_ROWS + 1),
        )
    else:
        # Stored-message pressure is a proxy. Only the checkpoint owner
        # chooses the installed cut; a missing cut has its own labeled state.
        activity_clause = (
            " AND julianday(t.updated_at)>=julianday(?) "
            "AND julianday(t.updated_at)<julianday(?)"
            if since is not None else ""
        )
        activity_params = (since, until) if since is not None else ()
        threads = db.execute(
            "SELECT t.id FROM threads t WHERE t.user_id=? AND t.project_id=? "
            f"AND {thread_available_sql('t')}{activity_clause}",
            (*scope, *activity_params),
        )
        rows: list[dict] = []
        for thread in threads:
            if time.monotonic() >= deadline:
                raise _timeout_error(metric, since)
            through_seq = current_installed_through_seq(thread["id"], db=db)
            counts = db.execute(
                "SELECT count(*) AS stored_messages, "
                "coalesce(sum(length(content)),0)/4 AS approx_stored_tokens "
                "FROM messages WHERE thread_id=? AND seq>?",
                (thread["id"], through_seq if through_seq is not None else 0),
            ).fetchone()
            if counts["stored_messages"]:
                rows.append({
                    "thread_id": thread["id"],
                    "checkpoint_state": "installed" if through_seq is not None else "no_checkpoint",
                    **dict(counts),
                })
                rows.sort(key=lambda row: (-row["approx_stored_tokens"], row["thread_id"]))
                del rows[TOP_PRESSURE_ROWS:]
        return rows
    rows = [dict(row) for row in cursor.fetchall()]
    if metric == "checkpoint_health":
        for row in rows:
            row["unrecovered"] = row["n"] - (row["recovered"] or 0) if row["status"] == "failed" else 0
            if row["status"] != "installed":
                del row["zero_entry"], row["limit_refusal"]
    if len(rows) > MAX_ROWS:
        raise AuditReadError("result_limit", "Audit result exceeds the fixed row limit; narrow the window.")
    return rows


def _register_functions(db: sqlite3.Connection) -> None:
    """The canonical classifiers the metrics' SQL calls, so no query keeps its own copy."""
    db.create_function(
        "safe_rejection_category", 1,
        lambda value: safe_rejection(value)[0], deterministic=True,
    )
    db.create_function(
        "usage_limit_refusal", 2,
        lambda harness, text: int(harness_cause_kind(harness, None, text) == "usage_limit"),
        deterministic=True,
    )


def _read_audit_metric(
    actor_thread_id: str,
    user_id: str | None,
    metric: str,
    *,
    since: str | None = None,
    until: str | None = None,
    readers: Mapping[str, Callable[..., list]] | None = None,
) -> dict:
    """Read one fixed metric after binding the actor to its owned project."""
    if metric not in AUDIT_METRICS:
        raise AuditReadError("invalid_metric", "Choose one of: " + ", ".join(AUDIT_METRICS) + ".")
    start, end = _window(metric, since, until)
    if not actor_thread_id:
        raise AuditReadError("scope_denied", "An authenticated caller thread is required.")
    deadline = time.monotonic() + TIMEOUT_SECONDS
    try:
        with closing(sqlite3.connect(DB_PATH.as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA busy_timeout=250")
            stop_at(db, deadline)
            _register_functions(db)
            # Bind identity and all metric rows to one read snapshot.
            db.execute("SAVEPOINT scoped_audit_read")
            actor = db.execute(
                "SELECT user_id,project_id FROM threads t WHERE t.id=? "
                f"AND {thread_available_sql('t')}", (actor_thread_id,)
            ).fetchone()
            if (
                actor is None
                or not actor["user_id"]
                or not actor["project_id"]
                or (user_id is not None and actor["user_id"] != user_id)
            ):
                raise AuditReadError(
                    "scope_denied", "Audit reads require a caller-owned thread in a project."
                )
            if metric in _READER_METRICS:
                assert start is not None and end is not None
                hours_metric = metric in _HOURS_READER_METRICS
                reader = (readers or {}).get(metric)
                if reader is None:
                    raise AuditReadError("unavailable", "This metric's reader was not supplied by the "
                                          "caller; report it as a defect. A host lease will not fix it.")
                # The hours metrics also take the metric name and the project scope.
                rows = (reader(db, metric, actor["user_id"], actor["project_id"], start, end,
                               MAX_ROWS + 1) if hours_metric else
                        reader(db, actor["user_id"], start, end, MAX_ROWS + 1))
                if len(rows) > MAX_ROWS:
                    raise AuditReadError("result_limit", "Audit result exceeds the fixed row limit; narrow the window.")
            elif metric in _WINDOWED_READERS:
                assert start is not None and end is not None
                rows = _WINDOWED_READERS[metric](db, actor["user_id"], start, end)
            else:
                rows = _query(db, metric, actor["user_id"], actor["project_id"], start, end, deadline)
            if time.monotonic() >= deadline:
                raise _timeout_error(metric, since)
            db.execute("RELEASE scoped_audit_read")
    except sqlite3.Error as exc:
        if "interrupted" in str(exc).lower() or time.monotonic() >= deadline:
            raise _timeout_error(metric, start) from exc
        # SQLite's own message names its error class (malformed JSON, locked), never a row.
        logging.getLogger(__name__).warning(
            "audit read %s refused: %s: %s", metric, type(exc).__name__, exc)
        raise AuditReadError("unavailable", "Audit store is unavailable; use a reviewed lease if authorized.") from exc
    result: dict[str, object] = {
        "metric": metric,
        "scope": "install_accounts" if metric == "limit_stops" else "install" if metric == "set_aside" else (
            "caller_user" if metric in _CALLER_USER_METRICS else "caller_user_and_project"
        ),
        "window": [start, end] if start is not None else None,
        "rows": rows,
    }
    if metric == "stored_message_pressure":
        result["rank_limit"] = TOP_PRESSURE_ROWS
    if len(json.dumps(result, separators=(",", ":")).encode("utf-8")) > MAX_BYTES:
        raise AuditReadError("result_limit", "Audit result exceeds the byte limit; narrow the window.")
    return result


def read_audit_metric(
    actor_thread_id: str,
    user_id: str | None,
    metric: str,
    *,
    since: str | None = None,
    until: str | None = None,
    readers: Mapping[str, Callable[..., list]] | None = None,
) -> dict:
    """Read a fixed metric and count success or denial without private contents."""
    metric_name = metric if metric in AUDIT_METRICS else "invalid"
    try:
        result = _read_audit_metric(
            actor_thread_id, user_id, metric, since=since, until=until, readers=readers,
        )
    except AuditReadError as exc:
        emit_product_event(
            "audit_read", "denied",
            properties={"metric": metric_name, "category": exc.category},
        )
        raise
    emit_product_event(
        "audit_read", "succeeded", properties={"metric": metric_name}
    )
    return result
