"""TEMPORARY: one startup log line that counts the rows file lists show, by why each stays.

Remove this module and ``_schedule_pane_census`` in ``app_startup_runtime`` once the counts
have been read from a running install. It exists because no route reads a
running install's registry, and the repair for old rows that never leave a
chat's file list needs to know which kind of row holds them there.

It is read-only and SQL-only, so it does no disk work. It logs counts and
labels only, never a path, thread id or file name; the names it logs are a
repository's ``owner/name`` and its pull request numbers (see ``open_pr_repo``). Every row the file list shows falls
into exactly one class, checked in this order:

* ``pinned``: the owner pinned it.
* ``subscriber``: a recent subscriber row (another thread's file).
* ``commented_doc``: a durable workspace document the person commented on.
* ``open_pr`` / ``ended_pr``: a pull request, still open or merged/closed.
* ``taskless``: registered with no task. Settlement reaches it only once its
  thread accepts a later task, so ``taskless_worker`` and ``taskless_chat``
  split it by whether the thread is a worker (it has a parent thread) or not.
* ``task_ended``: its task is finished, archived or gone, yet the row stays.
* ``task_open``: its task is still open.

Each class is also counted by age (``<7d``, ``7-30d``, ``>=30d`` since it was
registered), and again as ``unseen.<class>`` for rows on a thread that is
archived, purged or gone, whose file list nobody opens. ``open_pr_repo.<owner/name>``
splits ``open_pr`` by repository, to show where a pull request's end was never
recorded. For each such repository, ``open_pr_prs`` counts its distinct pull
requests, ``open_pr_numbers`` lists them (to compare against GitHub), and the
``pr_webhook_*`` / ``pr_closed_7d`` figures say whether GitHub's pull request
webhooks reach this install at all, and what became of the closing ones. There
are also per-thread figures, and the count of files a file-list open checks on
disk (``reconcile_*``).
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

from loguru import logger

from infra.database import get_db
from infra.webhook_delivery_log import SYNTHETIC_DELIVERY_PREFIXES
from plans.public import TERMINAL_STATES
from registry.identity_bridge import OWNER_REGISTRATION_STATES
from registry.retirement_predicate import (
    ENDED_PULL_REQUEST,
    PULL_REQUEST_EXEMPT,
    USER_COMMENTED_DOCUMENT_EXEMPT,
)
from registry.view import _pane_visible_where

_THREAD_SCOPE = "r.parent_thread_id=? AND "
_TERMINAL_SQL = ", ".join(f"'{state}'" for state in sorted(TERMINAL_STATES))

_CLASS = f"""CASE
    WHEN r.relationship_state='owner-pinned' THEN 'pinned'
    WHEN r.relationship_state='subscriber-recent' THEN 'subscriber'
    WHEN {USER_COMMENTED_DOCUMENT_EXEMPT} THEN 'commented_doc'
    WHEN {PULL_REQUEST_EXEMPT} THEN 'open_pr'
    WHEN {ENDED_PULL_REQUEST} THEN 'ended_pr'
    WHEN r.origin_plan_node_id IS NULL AND t.parent_thread_id IS NOT NULL
        THEN 'taskless_worker'
    WHEN r.origin_plan_node_id IS NULL THEN 'taskless_chat'
    WHEN n.id IS NULL OR n.archived_at IS NOT NULL
         OR n.state IN ({_TERMINAL_SQL}) THEN 'task_ended'
    ELSE 'task_open'
END"""

#: The census's two time boundaries, shared by the row ages and the webhook delivery
#: windows so the delivery figures cover the same span as the rows they explain.
#: Basis: the delivery figures are only meaningful against GitHub's own list for the
#: same span, read by hand once after the line is logged. A week of closings is a
#: list short enough to compare number by number; 30 days covers every ``open_pr``
#: row in the ``<7d`` and ``7-30d`` buckets, whose webhooks fall inside it.
_WEEK_DAYS = 7
_MONTH_DAYS = 30

_AGE = f"""CASE
    WHEN julianday('now') - julianday(r.created_at) < {_WEEK_DAYS} THEN '<7d'
    WHEN julianday('now') - julianday(r.created_at) < {_MONTH_DAYS} THEN '7-30d'
    ELSE '>=30d'
END"""


#: A thread whose file list nobody opens any more.
_UNSEEN = "(t.id IS NULL OR t.lifecycle_state IN ('archived','purged'))"

#: The ``owner/name`` part of a pull request's ``owner/name#N`` id.
_REPO = "substr(i.external_id, 1, instr(i.external_id, '#') - 1)"


def _all_threads_where() -> tuple[str, list]:
    """The file list's own filter, with its one-thread condition taken off."""
    clause, params = _pane_visible_where()
    if not clause.startswith(_THREAD_SCOPE):
        raise RuntimeError("the file list's filter no longer starts with its thread")
    return clause[len(_THREAD_SCOPE):], params


def _stamp(moment: datetime) -> str:
    """The delivery log's ``created_at`` form, so string order is time order."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _pull_request_deliveries(db, repositories: list[str]) -> dict[str, int | str]:
    """Real (not polled) pull request webhook deliveries for each repository.

    Reads only the last ``_MONTH_DAYS`` through the delivery log's (event_type,
    created_at) index: how many arrived, the day of the newest in that window, and
    the closing ones of the last ``_WEEK_DAYS`` by status. A delivery older than
    the window is not seen, so ``none`` means none in the window, not none ever.
    """
    now = datetime.now(UTC)
    synthetic = " AND ".join("delivery_id NOT LIKE ?" for _ in SYNTHETIC_DELIVERY_PREFIXES)
    synthetic_params = [f"{prefix}%" for prefix in SYNTHETIC_DELIVERY_PREFIXES]
    arrived: dict[str, tuple[int, str]] = {}
    for row in db.execute(
        f"""SELECT lower(repo) AS repo, COUNT(*) AS deliveries, MAX(created_at) AS newest
              FROM webhook_deliveries
             WHERE event_type='pull_request' AND created_at >= ? AND {synthetic}
             GROUP BY 1""",
        [_stamp(now - timedelta(days=_MONTH_DAYS)), *synthetic_params],
    ):
        arrived[row["repo"] or ""] = (row["deliveries"], str(row["newest"])[:10])
    closed: dict[str, dict[str, int]] = {}
    for row in db.execute(
        f"""SELECT lower(repo) AS repo, status, COUNT(*) AS deliveries
              FROM webhook_deliveries
             WHERE event_type='pull_request' AND action='closed' AND created_at >= ?
               AND {synthetic}
             GROUP BY 1, 2""",
        [_stamp(now - timedelta(days=_WEEK_DAYS)), *synthetic_params],
    ):
        closed.setdefault(row["repo"] or "", {})[str(row["status"])] = row["deliveries"]
    facts: dict[str, int | str] = {}
    for repo in repositories:
        deliveries, newest = arrived.get(repo.lower(), (0, "none"))
        facts[f"pr_webhooks_30d.{repo}"] = deliveries
        facts[f"pr_webhook_last_30d.{repo}"] = newest
        by_status = closed.get(repo.lower(), {})
        facts[f"pr_closed_7d.{repo}"] = sum(by_status.values())
        for status, number in by_status.items():
            facts[f"pr_closed_7d.{repo}.{status}"] = number
    return facts


def _number_order(number: str) -> tuple[bool, int, str]:
    return (not number.isdigit(), int(number) if number.isdigit() else 0, number)


def _open_pull_requests(db, where: str, params: list) -> dict[str, int | str]:
    """``open_pr`` rows by repository, the distinct pull requests behind them, and their webhooks."""
    facts: dict[str, int | str] = {}
    for row in db.execute(
        f"""SELECT {_REPO} AS repo, COUNT(*) AS rows
              FROM artifact_identities i
              JOIN artifact_registrations r ON r.artifact_id = i.id
              LEFT JOIN threads t ON t.id = r.parent_thread_id
              LEFT JOIN plan_nodes n ON n.id = r.origin_plan_node_id
             WHERE {where} AND ({_CLASS})='open_pr'
             GROUP BY 1""",
        params,
    ):
        facts[f"open_pr_repo.{row['repo'] or 'unknown'}"] = row["rows"]
    open_numbers: dict[str, set[str]] = {}
    for row in db.execute(
        f"""SELECT DISTINCT i.external_id AS pull_request
              FROM artifact_identities i
              JOIN artifact_registrations r ON r.artifact_id = i.id
              LEFT JOIN threads t ON t.id = r.parent_thread_id
              LEFT JOIN plan_nodes n ON n.id = r.origin_plan_node_id
             WHERE {where} AND ({_CLASS})='open_pr'""",
        params,
    ):
        repo, _, number = str(row["pull_request"] or "").partition("#")
        open_numbers.setdefault(repo or "unknown", set()).add(number or "?")
    for repo, numbers in sorted(open_numbers.items()):
        facts[f"open_pr_prs.{repo}"] = len(numbers)
        facts[f"open_pr_numbers.{repo}"] = ",".join(sorted(numbers, key=_number_order))
    facts.update(_pull_request_deliveries(db, sorted(open_numbers)))
    return facts


def count(db) -> dict[str, int | str]:
    """Return labeled counts of every row file lists show; no paths or thread ids."""
    where, params = _all_threads_where()
    counts: dict[str, int | str] = {}
    for row in db.execute(
        # Grouped by position: a bare alias such as ``kind`` would bind to a
        # joined table's column of that name instead (plan_nodes has one).
        f"""SELECT {_CLASS} AS census_class, {_AGE} AS census_age, COUNT(*) AS rows
              FROM artifact_identities i
              JOIN artifact_registrations r ON r.artifact_id = i.id
              LEFT JOIN threads t ON t.id = r.parent_thread_id
              LEFT JOIN plan_nodes n ON n.id = r.origin_plan_node_id
             WHERE {where}
             GROUP BY 1, 2""",
        params,
    ):
        counts[f"{row['census_class']}.{row['census_age']}"] = row["rows"]
    for row in db.execute(
        f"""SELECT {_CLASS} AS census_class, COUNT(*) AS rows
              FROM artifact_identities i
              JOIN artifact_registrations r ON r.artifact_id = i.id
              LEFT JOIN threads t ON t.id = r.parent_thread_id
              LEFT JOIN plan_nodes n ON n.id = r.origin_plan_node_id
             WHERE {where} AND {_UNSEEN}
             GROUP BY 1""",
        params,
    ):
        counts[f"unseen.{row['census_class']}"] = row["rows"]
    counts.update(_open_pull_requests(db, where, params))
    per_thread = db.execute(
        f"""SELECT COUNT(*) AS threads, COALESCE(MAX(rows), 0) AS max_rows,
                   COALESCE(SUM(rows >= 50), 0) AS over_50,
                   COALESCE(SUM(rows >= 200), 0) AS over_200
              FROM (SELECT r.parent_thread_id, COUNT(*) AS rows
                      FROM artifact_identities i
                      JOIN artifact_registrations r ON r.artifact_id = i.id
                     WHERE {where}
                     GROUP BY r.parent_thread_id)""",
        params,
    ).fetchone()
    counts.update({
        "threads": per_thread["threads"],
        "thread_max": per_thread["max_rows"],
        "threads_ge_50": per_thread["over_50"],
        "threads_ge_200": per_thread["over_200"],
    })
    placeholders = ",".join("?" for _ in OWNER_REGISTRATION_STATES)
    reconcile = db.execute(
        f"""SELECT COALESCE(SUM(rows), 0) AS total, COALESCE(MAX(rows), 0) AS max_rows
              FROM (SELECT COUNT(*) AS rows
                      FROM artifact_identities i
                      JOIN artifact_registrations r ON r.artifact_id = i.id
                     WHERE i.state='active'
                       AND r.relationship_state IN ({placeholders})
                       AND i.path IS NOT NULL AND i.path != ''
                     GROUP BY r.parent_thread_id)""",
        OWNER_REGISTRATION_STATES,
    ).fetchone()
    counts["reconcile_total"] = reconcile["total"]
    counts["reconcile_thread_max"] = reconcile["max_rows"]
    return counts


def log_census() -> None:
    """Log the counts as one INFO line; a failure logs and never stops startup."""
    started = time.monotonic()
    try:
        counts = count(get_db())
    except Exception:
        logger.exception("pane_census failed")
        return
    elapsed_ms = round((time.monotonic() - started) * 1000)
    # Number lists go last: a reader that clips a long line still sees every count.
    ordered = sorted(counts.items(), key=lambda item: (item[0].startswith("open_pr_numbers."), item[0]))
    fields = " ".join(f"{key}={value}" for key, value in ordered)
    logger.info("pane_census: elapsed_ms={} {}", elapsed_ms, fields)
