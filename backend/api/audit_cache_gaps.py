"""Prompt-cache gaps per kind of thread: would Claude calls cost less on the 1-hour cache?

For each kind of thread, would Claude calls cost less on Anthropic's 1-hour
prompt cache than on the 5-minute one? The answer is read from the gaps
between the thread's recorded Claude calls. Nothing here records, stores or
indexes anything.

Each fact has one owner (no second mapping):

* **Claude calls.** Source ``CLAUDE_CODE_SOURCE`` -- the harness source is
  durable evidence of the harness (``llm.pricing.is_historical_subscription_usage``)
  -- or a model the catalog places on the claude-code harness (``models.harness``,
  which ``llm.resolution.catalog_row`` resolves through; harness rows are
  written with ``id == litellm_model``). No model-name prefix is matched.
  Native-turn and External-endpoint rows are not counted: the writer contract
  (``core.measurement_pricing``'s docstring) proves cache counts only for the
  harness, checkpoint and review writers.
* **Priceable rows.** ``core.measurement_token_contract.priceable_usage_predicate``.
* **Whole prompt (the P term).** ``prompt_tokens`` carries the uncached prompt
  and the cache columns the rest, disjoint
  (``infra.provider_usage.TokenUsage.ledger_row``); the sum is what
  ``core.measurement_pricing.input_tier_sql`` tiers on and
  ``TokenUsage.input_total`` names.
* **Whole-turn rows.** ``plans.usage_calls.record_turn_fallback`` writes a
  Turn's whole volume under usage key ``"terminal"`` when the ledger holds no
  receipt of the Turn's calls; the row carries
  ``infra.turn_usage_receipts._receipt_id(turn_id, "terminal")`` as its id --
  the identity ``infra.turn_usage_remainder`` excludes. The id is the only
  mark such a row carries, so it is computed here and set apart before gaps
  run: never a call, never a previous call.
* **Thread kind.** ``api.audit_kinds.KIND_CASE``, mapped to the report's four
  kinds; the two host-access review sources merge into one ``access_review``.
  ``other_chat``, ``chat_naming``, ``document_review`` and ``other`` are not
  reported.
* **Call sequences.** A review is recorded on the requesting agent's thread
  (``host_access/review_telemetry.py``'s ``usage_thread_id``: the supplied
  thread, else the payload's ``root_thread_id``), so a review between two
  agent calls is not the agent's previous Claude call: the gap sequence
  partitions by thread and by whether the row is an access review. Review
  calls follow other reviews; checkpoint rows stay in the thread's own
  sequence.
* **Installed checkpoint.** A ``checkpoint_sizes`` row on the same thread, which
  the install writes in its own transaction with its install time, any trigger.
  Installs from before that table existed have no row, so a window that reaches
  back before the first row is refused rather than read as holding no checkpoint.

The break-even: with target calls the 5-to-60-minute gaps that hold no installed
checkpoint,

    1-hour cost minus 5-minute cost = 0.75 x W0 - (1.25 - r) x P

with r the model's read rate over input.

* ``P``: sum over target calls of min(previous call's whole prompt, this
  call's whole prompt) -- the cacheable prefix each target call could read.
* ``W0``: all recorded cache writes, minus, on each target call, min(its
  recorded cache write, its P term less its recorded cache read) -- the
  rewrite of the prefix it did not read. On the 5-minute cache a target call
  reads nothing and rewrites P plus its new tokens N; on the 1-hour cache it
  reads P and writes N; either way N stays in W0, so no assumption about
  which cache life the window ran on is needed. Writes after gaps over 60
  minutes or after a checkpoint stay in W0: they happen under either cache
  life, at 2.0 on the 1-hour cache against 1.25 on the 5-minute one -- the
  0.75.
* Target calls are reads on the 1-hour cache and rewrites on the 5-minute
  one: the 1.25 write less the model's read rate. Negative means the 1-hour
  cache pays. A target call's recorded read is either a 1-hour read (the
  saving) or, on the 5-minute cache, a prefix another sequence kept warm,
  which happens under either cache life. Which one is not recorded, so P
  runs from the whole P term down to ``P_unread`` (each target call's P
  term less its read, floored at zero), and the formula is reported across
  both.

Weights relative to fresh input come from each Anthropic row of
``llm.list_prices`` (1-hour write, 5-minute write and read over input). A Claude
Code row records the alias it was called with, not the model that served it,
so the formula is reported as its lowest and highest value across the list's
rows (``api.audit_cache_gaps_fold``).

Caveats the report states: a row's time is when the finished call was
recorded and gaps run end to end, so calls near 5 or 60 minutes can land one
bin high; which cache life was in force is not read here; the first call in
the window looks back 60 minutes and reads as over 60 minutes when the
lookback holds no previous call; call run time is not available because call
start is not stored for Claude Code.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

from api.audit_cache_gaps_agents import add_agent_counts
from api.audit_cache_gaps_fold import _REPORT_KIND, _SHARE_LABELS, _fold
from api.audit_kinds import KIND_CASE
from api.audit_restart_holds import COUNTS_FROM_SQL
from core.measurement_token_contract import (
    CHECKPOINT_SOURCE, CLAUDE_CODE_SOURCE, HOST_ACCESS_ACTION_REVIEW_SOURCE,
    HOST_ACCESS_APPLICATION_REVIEW_SOURCE, priceable_usage_predicate,
)
from infra.audit_reads import AuditReadError
from infra.turn_usage_receipts import _receipt_id

#: The sources a counted call can come from: the Claude Code harness, the
#: checkpoint writer, and the two host-access review writers. Each source's
#: text is owned by core.measurement_token_contract; none is re-listed here.
_CANDIDATE_SOURCES = {
    "cc_source": CLAUDE_CODE_SOURCE,
    "checkpoint_source": CHECKPOINT_SOURCE,
    "application_review_source": HOST_ACCESS_APPLICATION_REVIEW_SOURCE,
    "action_review_source": HOST_ACCESS_ACTION_REVIEW_SOURCE,
}

#: Gap bins in minutes: under 5, 5 to 60 inclusive, over 60. The first call in
#: the window looks back this far for the previous Claude call in its sequence;
#: 60 minutes is enough to tell 'over 60 min'.
_LOOKBACK = timedelta(minutes=60)
_UNDER_5_MINUTES = 5.0
_TARGET_UPPER_MINUTES = 60.0

#: The candidate filter shared by the turn scan and the whole-turn count: the
#: candidate sources, the priceable contract, and Claude by source or by
#: catalog harness. Each statement writes its own window bounds.
_CANDIDATE_FILTER = (
    "u.source IN (:cc_source,:checkpoint_source,"
    ":application_review_source,:action_review_source) "
    f"AND {priceable_usage_predicate('u')} "
    "AND (u.source=:cc_source OR u.model IN (SELECT value FROM json_each(:claude_models)))"
)
_CANDIDATE_WHERE = "u.created_at>=:lookback AND u.created_at<:until AND " + _CANDIDATE_FILTER

#: The turns whose calls are candidates in the window: every id a whole-turn
#: fallback row could carry is derived from them in Python, because SQLite has
#: no sha256 and the receipt identity is the ledger's own formula
#: (``infra.turn_usage_receipts._receipt_id``).
_TURN_IDS_SQL = (
    "SELECT DISTINCT u.turn_id FROM llm_usage u "
    "JOIN threads t ON t.id=u.thread_id AND t.user_id=:user_id "
    "WHERE u.turn_id IS NOT NULL AND " + _CANDIDATE_WHERE
)

#: Whole-turn rows counted apart: the ledger's primary key turns each derived
#: identity into at most one row lookup, so this reads only the fallback rows
#: that exist, never the whole candidate set again. The join is driven FROM the
#: identity set so the planner seeks the primary key per identity, and it is a
#: CROSS JOIN because SQLite never reorders one: as a plain JOIN, SQLite 3.53
#: and later still put the window scan first. Written as a
#: filter on ``u`` (``u.id IN (SELECT value FROM json_each(...))``), the planner
#: keeps the window's source+created_at scan and only bloom-filters its rows,
#: re-reading the whole window (measured on a census-sized copy: the 7-day
#: whole-turn read 0.33-0.89 s that way against 0.09 s driven from the set,
#: 2026-12-17). Identical rows either way: same predicates, same joins.
_WHOLE_TURN_SQL = (
    "SELECT " + KIND_CASE + " AS kind, count(*) AS whole_turn_rows "
    "FROM json_each(:terminal_ids) AS j "
    "CROSS JOIN llm_usage u ON u.id=j.value "
    "JOIN threads t ON t.id=u.thread_id AND t.user_id=:user_id "
    "WHERE u.created_at>=:start AND u.created_at<:until AND " + _CANDIDATE_FILTER + " "
    "GROUP BY kind"
)

#: The bucket-count columns, one pair per fixed share bucket: target calls and
#: the under-5-minute control, bucketed on cache read over the call's P term.
_BUCKET_COLUMNS = ", ".join(
    f"sum(CASE WHEN is_target=1 AND share_idx={index} THEN 1 ELSE 0 END) AS target_bucket_{index},"
    f" sum(CASE WHEN is_control=1 AND share_idx={index} THEN 1 ELSE 0 END) AS control_bucket_{index}"
    for index in range(len(_SHARE_LABELS))
)

#: One pass over the candidate calls: the previous Claude call in the row's own
#: sequence -- its thread, with access reviews apart, because a review is
#: recorded on the requesting agent's thread and is not that agent's previous
#: call (whole-turn rows already set apart, so never a previous call) -- the
#: gap in minutes, the P term, the bin, whether an installed checkpoint fell
#: inside the gap, and the hit-share bucket of target and control calls.
#: Aggregated at the finest grain the report folds: kind, thread, bin,
#: checkpoint split and vendor account. Calls at the same instant are ordered by the
#: ledger's primary key, so the same rows always give the same previous call
#: whatever order they were written or scanned in.
#:
#: The whole-turn exclusion is a ``NOT IN`` over the derived id set, not a join
#: against it: the planner bloom-filters an ``IN``/``NOT IN`` subquery, so the
#: check stays O(1) per row however large the set, while a ``LEFT JOIN`` on
#: ``json_each`` scans the set for every candidate row -- at census volume
#: (35k ids over 240k rows) that never finishes (measured: >300 s unbounded,
#: 2026-12-15).
#:
#: ``flagged`` is MATERIALIZED so the checkpoint test runs once per call: as a
#: plain block it is merged into every block that names ``cp_inside`` and planned
#: once per reference (14 copies on SQLite 3.53.1 and 3.54.1). ``installs`` lists
#: the window's installs once, by install time, and each call looks up its own
#: thread's. A gap starts at or after the lookback and ends before the window
#: does, so no install inside one is left out. They come from ``checkpoint_sizes``
#: and never ``checkpoints``: a row there keeps ``installed_at`` after its large
#: text, so finding it walks that text for every checkpoint of the thread. All
#: these times are the same naive UTC text, so they compare as text.
_MAIN_SQL = (
    "WITH scanned AS (\n"
    "  SELECT u.id, u.thread_id, u.created_at, u.prompt_tokens,\n"
    "         u.cache_creation_tokens, u.cache_read_tokens, u.vendor_account_id,\n"
    "         CASE WHEN u.source IN (:application_review_source,:action_review_source)\n"
    "              THEN 1 ELSE 0 END AS is_review,\n"
    f"         {KIND_CASE} AS kind\n"
    "  FROM llm_usage u\n"
    "  JOIN threads t ON t.id=u.thread_id AND t.user_id=:user_id\n"
    "  WHERE " + _CANDIDATE_WHERE + "\n"
    "  AND u.id NOT IN (SELECT value FROM json_each(:terminal_ids))\n"
    "),\n"
    "with_lag AS (\n"
    "  SELECT s.kind, s.thread_id, s.created_at, s.prompt_tokens,\n"
    "         s.cache_creation_tokens, s.cache_read_tokens, s.vendor_account_id,\n"
    "         LAG(s.created_at) OVER w AS prev_at,\n"
    "         LAG(s.prompt_tokens+s.cache_creation_tokens+s.cache_read_tokens) OVER w AS prev_prompt\n"
    "  FROM scanned s\n"
    "  WINDOW w AS (PARTITION BY s.thread_id, s.is_review ORDER BY s.created_at, s.id)\n"
    "),\n"
    "gapped AS (\n"
    "  SELECT c.kind, c.thread_id, c.prompt_tokens, c.cache_creation_tokens,\n"
    "         c.cache_read_tokens, c.vendor_account_id, c.prev_at, c.created_at,\n"
    "         (julianday(c.created_at)-julianday(c.prev_at))*1440.0 AS gap_minutes,\n"
    "         CASE WHEN c.prev_at IS NOT NULL THEN\n"
    "           MIN(c.prompt_tokens+c.cache_creation_tokens+c.cache_read_tokens, c.prev_prompt)\n"
    "         END AS p_term\n"
    "  FROM with_lag c\n"
    "  WHERE c.created_at>=:start\n"
    "),\n"
    "binned AS (\n"
    "  SELECT g.*, CASE\n"
    "    WHEN g.gap_minutes IS NULL THEN 3\n"
    f"    WHEN g.gap_minutes < {_UNDER_5_MINUTES} THEN 1\n"
    f"    WHEN g.gap_minutes <= {_TARGET_UPPER_MINUTES} THEN 2\n"
    "    ELSE 3 END AS bin\n"
    "  FROM gapped g\n"
    "),\n"
    "installs AS MATERIALIZED (\n"
    "  SELECT thread_id, installed_at FROM checkpoint_sizes\n"
    "  WHERE installed_at>:lookback AND installed_at<:until\n"
    "),\n"
    "flagged AS MATERIALIZED (\n"
    "  SELECT b.kind, b.thread_id, b.bin, b.vendor_account_id, b.prompt_tokens,\n"
    "         b.cache_creation_tokens, b.cache_read_tokens, b.p_term,\n"
    "         CASE WHEN b.bin=2 AND EXISTS (\n"
    "           SELECT 1 FROM installs cp\n"
    "           WHERE cp.thread_id=b.thread_id\n"
    "             AND cp.installed_at>b.prev_at AND cp.installed_at<=b.created_at\n"
    "         ) THEN 1 ELSE 0 END AS cp_inside\n"
    "  FROM binned b\n"
    "),\n"
    "scored AS (\n"
    "  SELECT f.kind, f.thread_id, f.bin, f.cp_inside, f.vendor_account_id, f.prompt_tokens,\n"
    "         f.cache_creation_tokens, f.cache_read_tokens, f.p_term,\n"
    "         CASE WHEN f.bin=2 AND f.cp_inside=0 THEN 1 ELSE 0 END AS is_target,\n"
    "         CASE WHEN f.bin=1 THEN 1 ELSE 0 END AS is_control,\n"
    "         CASE WHEN f.p_term IS NULL OR f.p_term<=0 THEN NULL\n"
    "              WHEN f.cache_read_tokens=0 THEN 0\n"
    "              ELSE CAST(f.cache_read_tokens AS REAL)/f.p_term END AS share\n"
    "  FROM flagged f\n"
    "),\n"
    "bucketed AS (\n"
    "  SELECT s.kind, s.thread_id, s.bin, s.cp_inside, s.vendor_account_id, s.prompt_tokens,\n"
    "         s.cache_creation_tokens, s.cache_read_tokens, s.p_term,\n"
    "         s.is_target, s.is_control,\n"
    "         CASE WHEN s.share IS NULL THEN NULL\n"
    "              WHEN s.share=0 THEN 0\n"
    "              WHEN s.share<=0.25 THEN 1 WHEN s.share<=0.5 THEN 2\n"
    "              WHEN s.share<=0.75 THEN 3 WHEN s.share<=0.95 THEN 4\n"
    "              WHEN s.share<=1.0 THEN 5 ELSE 6 END AS share_idx\n"
    "  FROM scored s\n"
    ")\n"
    "SELECT kind, thread_id, bin, cp_inside, vendor_account_id,\n"
    "  count(*) AS calls,\n"
    "  sum(prompt_tokens) AS fresh_tokens,\n"
    "  sum(cache_creation_tokens) AS cache_write_tokens,\n"
    "  sum(cache_read_tokens) AS cache_read_tokens,\n"
    "  sum(CASE WHEN is_target=1 THEN p_term ELSE 0 END) AS target_p,\n"
    "  sum(CASE WHEN is_target=1 THEN MIN(cache_creation_tokens, MAX(p_term-cache_read_tokens, 0))\n"
    "      ELSE 0 END) AS target_write_sub,\n"
    "  sum(CASE WHEN is_target=1 THEN cache_read_tokens ELSE 0 END) AS target_reads,\n"
    "  sum(CASE WHEN is_target=1 THEN MAX(p_term-cache_read_tokens, 0) ELSE 0 END)\n"
    "      AS target_unread_p,\n"
    "  sum(CASE WHEN is_target=1 THEN 1 ELSE 0 END) AS target_calls,\n"
    "  sum(CASE WHEN is_control=1 THEN p_term ELSE 0 END) AS control_p,\n"
    "  sum(CASE WHEN is_control=1 THEN cache_read_tokens ELSE 0 END) AS control_reads,\n"
    + _BUCKET_COLUMNS + "\n"
    "FROM bucketed\n"
    "GROUP BY kind, thread_id, bin, cp_inside, vendor_account_id\n"
    "ORDER BY kind, thread_id, bin, cp_inside, vendor_account_id"
)

#: Whether some checkpoint was installed before ``checkpoint_sizes`` existed, so
#: has no row there. Such a checkpoint was installed, so started, before the first
#: saved install. The walk goes in start order and ends at the first one without a
#: row (1) or the first that started after that install (0), so it reads a few
#: checkpoints however many there are. ``started_at`` lies past a row's large text.
_UNSAVED_INSTALL_SQL = (
    "SELECT unsaved FROM (SELECT c.generation_order, c.started_at, c.status='installed' AND NOT EXISTS "
    "(SELECT 1 FROM checkpoint_sizes s WHERE s.generation_order=c.generation_order) AS unsaved "
    "FROM checkpoints c) WHERE unsaved OR started_at>=:first ORDER BY generation_order LIMIT 1"
)


def _stored(text: str) -> str:
    """One window bound as the ledger's naive UTC text, so its index is used."""
    return datetime.fromisoformat(text).replace(tzinfo=None).isoformat()


def _refuse_unknown_installs(db: sqlite3.Connection, lookback: str) -> None:
    """Refuse a window whose gaps can hold an install that no row records.

    Every install since the first saved one has a row, so only a window that
    reaches back before it needs the walk over the oldest checkpoints.
    """
    first = db.execute(COUNTS_FROM_SQL).fetchone()
    if first is not None and lookback >= first[0]:
        return
    oldest = db.execute(_UNSAVED_INSTALL_SQL, {"first": first and first[0]}).fetchone()
    if oldest is None or not oldest[0]:
        return
    if first is None:
        raise AuditReadError(
            "invalid_window", "cache_gaps cannot answer yet: it needs saved checkpoint install times, "
            "and no checkpoint has been installed since this install began saving them.")
    start = datetime.fromisoformat(first[0]) + _LOOKBACK
    raise AuditReadError(
        "invalid_window", f"cache_gaps can answer for windows that start at {start.isoformat()}Z or "
        "later: checkpoint install times were not saved before then.")


def _claude_models(db: sqlite3.Connection) -> str:
    """The catalog's Claude Code identities as a JSON array for ``json_each``.

    ``models.harness`` is the field the catalog resolves through; a row whose
    model is listed here ran on the claude-code harness. An empty catalog
    leaves the set empty: the harness source alone then decides, as durable
    evidence always does.
    """
    rows = db.execute("SELECT litellm_model FROM models WHERE harness='claude-code'").fetchall()
    return json.dumps(sorted(str(row[0]) for row in rows))


def _terminal_ids(db: sqlite3.Connection, params: dict) -> list[str]:
    """The whole-turn fallback row ids among the window's candidate turns.

    ``record_turn_fallback`` writes under usage key ``"terminal"`` and the
    projected row's id is ``_receipt_id(turn_id, "terminal")`` -- the ledger's
    own formula, the same identity ``infra.turn_usage_remainder`` excludes.
    """
    rows = db.execute(_TURN_IDS_SQL, params).fetchall()
    return sorted({_receipt_id(str(row[0]), "terminal") for row in rows})


def read_cache_gaps(db: sqlite3.Connection, user_id: str, since: str, until: str,
                    limit: int) -> list[dict]:
    """Return one row per report kind over the caller's user's Claude calls.

    Gaps run from the previous recorded Claude call in the row's own sequence
    (its thread, access reviews apart) to this one's recording time, end to
    end; the first call in the window looks back 60 minutes and reads as over
    60 minutes when the lookback holds no previous call. Whole-turn fallback
    rows are counted apart, never as calls. A call whose P term is zero is
    counted but sits in no hit-share bucket.
    """
    start_dt = datetime.fromisoformat(since)
    params = {
        "user_id": user_id,
        "start": _stored(start_dt.isoformat()),
        "until": _stored(until),
        "lookback": _stored((start_dt - _LOOKBACK).isoformat()),
        **_CANDIDATE_SOURCES,
        "claude_models": _claude_models(db),
    }
    _refuse_unknown_installs(db, params["lookback"])
    params["terminal_ids"] = json.dumps(_terminal_ids(db, params))
    groups = [dict(row) for row in db.execute(_MAIN_SQL, params).fetchall()]
    # Two underlying kinds can map onto one report kind (access_review), so
    # the whole-turn counts accumulate rather than overwrite.
    whole: dict[str, int] = {}
    for row in db.execute(_WHOLE_TURN_SQL, params).fetchall():
        kind = _REPORT_KIND.get(str(row["kind"]), str(row["kind"]))
        whole[kind] = whole.get(kind, 0) + int(row["whole_turn_rows"])
    rows = _fold(groups, whole)
    add_agent_counts(db, params, groups, rows, _LOOKBACK)
    return rows[:limit]
