"""The two cache_gaps counts that look at one agent at a time.

``cache_gaps`` adds up by kind of thread, which hides two things a choice of cache
life rests on: whether the agents of one kind pause alike, and how soon an agent is
called again after an idle checkpoint. Both are counted here from rows already
stored, and only counts and token sums leave: no thread, name or id.

* **Earn-back bands.** For one agent, the 1-hour cache costs ``premium x W0`` more
  in writes and saves at most ``saving x P`` (``api.audit_cache_gaps`` defines both
  terms). The band is the second over the first, at the listed model that saves the
  most, so it is the most the hour could have earned back. The edges come from the
  formula: at 100% the hour breaks even, and below 50% an agent would have to pause
  more than twice as much before it did.
* **Next call after an idle checkpoint.** Each idle checkpoint of a standing agent on
  Claude Code, and the time from its install to the first Claude usage recorded for that
  agent within the hour. A whole-turn row counts here, measured or not: the gaps leave
  it out because it is no single call, but it shows the agent was called, at the latest
  by the time it was written. A checkpoint is counted one hour after its install, so
  each has had its full hour and back-to-back windows add up. Workers never get an idle
  checkpoint (``infra.idle_checkpoints``).
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from api.audit_agent_hours import THREAD_KIND_SQL
from api.audit_cache_gaps_fold import _BIN_NAMES, _COEFFICIENTS, _REPORT_KIND

#: The most a token of P can save, per token of W0's extra write cost, on any listed model.
_BEST_RETURN = max(saving / premium for premium, saving in _COEFFICIENTS)

#: Band name and the lowest share of the extra write cost it holds, highest first.
_BANDS = (("100_pct_or_more", 1.0), ("50_to_100_pct", 0.5), ("under_50_pct", 0.0))

#: The kinds whose threads are one agent each: a review or a checkpoint is recorded on
#: the thread of the agent it was made for, so a band of those would not be a band of agents.
_AGENT_KINDS = ("top_level_agent", "worker")

#: The window's idle checkpoints and each one's next call. ``checkpoint_sizes`` lists
#: the installs by time, so only an agent's checkpoint is opened, by its key, and only
#: for its trigger and harness, which sit before the row's large text. CROSS JOIN keeps that order:
#: SQLite never reorders one. The next call is a search of one agent's usage over one
#: hour, on (thread_id, created_at): the unary ``+`` keeps SQLite off the source index,
#: which would walk that hour's Claude calls, whoever made them.
_NEXT_CALL_SQL = (
    "SELECT (julianday(next_at)-julianday(installed_at))*1440.0 AS minutes FROM (\n"
    "  SELECT s.installed_at, (\n"
    "    SELECT u.created_at FROM llm_usage u\n"
    "    WHERE u.thread_id=s.thread_id AND +u.source=:cc_source\n"
    "      AND u.created_at>s.installed_at\n"
    "      AND u.created_at<=strftime('%Y-%m-%dT%H:%M:%f',s.installed_at,:hour)\n"
    "    ORDER BY u.created_at LIMIT 1) AS next_at\n"
    "  FROM checkpoint_sizes s\n"
    "  CROSS JOIN threads t ON t.id=s.thread_id AND t.user_id=:user_id\n"
    "  CROSS JOIN checkpoints c ON c.generation_order=s.generation_order\n"
    "  WHERE s.installed_at>=:lookback AND s.installed_at<:counted_until\n"
    "    AND c.trigger='idle' AND c.source_harness='claude-code'\n"
    f"    AND {THREAD_KIND_SQL}='persistent_agent'\n"
    ")"
)


def _earn_back(groups: list[dict]) -> dict[str, dict]:
    """Agents and their W0 in each band, per kind."""
    agents: dict[tuple[str, str], list[int]] = {}
    for group in groups:
        kind = _REPORT_KIND.get(str(group["kind"]))
        if kind in _AGENT_KINDS:
            sums = agents.setdefault((kind, str(group["thread_id"])), [0, 0])
            sums[0] += int(group["target_p"])
            sums[1] += int(group["cache_write_tokens"]) - int(group["target_write_sub"])
    bands = {kind: {name: {"agents": 0, "W0": 0} for name, _ in _BANDS} for kind in _AGENT_KINDS}
    for (kind, _), (target_p, w0) in agents.items():
        if not (target_p or w0):
            continue  # Nothing written and nothing to save: either cache life costs the same.
        name = next(name for name, share in _BANDS if _BEST_RETURN * target_p >= share * w0)
        bands[kind][name]["agents"] += 1
        bands[kind][name]["W0"] += w0
    return bands


def _next_calls(db: sqlite3.Connection, params: dict, hour: timedelta) -> dict[str, int]:
    """Idle checkpoints by the time to the agent's next Claude call.

    One that had no call within its hour is over 60 minutes.
    """
    ended = min(datetime.fromisoformat(params["until"]), datetime.now(UTC).replace(tzinfo=None))
    counts = {name: 0 for name in _BIN_NAMES.values()}
    under, middle, over = _BIN_NAMES.values()
    bounds = {"counted_until": (ended - hour).isoformat(), "hour": f"+{hour.total_seconds()} seconds"}
    for (minutes,) in db.execute(_NEXT_CALL_SQL, {**params, **bounds}):
        counts[over if minutes is None else under if minutes < 5 else middle] += 1
    return counts


def add_agent_counts(db: sqlite3.Connection, params: dict, groups: list[dict],
                     rows: list[dict], hour: timedelta) -> None:
    """Add both counts to the report rows they belong to."""
    bands = _earn_back(groups)
    for row in rows:
        if row["kind"] in bands:
            row["hour_earns_back"] = bands[row["kind"]]
        if row["kind"] == "top_level_agent":
            row["next_call_after_idle_checkpoint"] = _next_calls(db, params, hour)
