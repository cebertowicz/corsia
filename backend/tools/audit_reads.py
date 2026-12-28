"""Agent-facing fixed audit reads with identity supplied by ToolRegistry."""

from __future__ import annotations

import json
from typing import Any

from core.tool_result_projection import HARNESS_TOOL_RESULT_BUDGET_TOKENS
from infra import audit_reads as audit_metric_reads
from infra.audit_reads import AUDIT_METRICS, MAX_ROWS, AuditReadError, read_audit_metric
from infra.db_async import run_in_db
from infra.sqlite_deadline import interrupt_at
from tools.base import Tool


#: What ``audit_read`` tells an agent about each metric, one block per metric, in the
#: order the tool lists them.
_CHECKPOINT_HEALTH = (
    "Read one current, bounded CORSIA audit metric without a host lease. checkpoint_health counts "
    "checkpoints in a UTC window, for the caller's project. One row per (trigger, status, mode). mode "
    "is warm (built from the thread's cached prompt) or cold. n is how many. On failed rows, "
    "recovered counts failures followed by a later install on the same thread, and unrecovered those "
    "with none. On installed rows, zero_entry counts installs whose saved-entries list is empty, and "
    "limit_refusal counts installs whose installed text is a provider usage-limit refusal (expected "
    "0; a keyword match, so a short text that mentions quota or billing also counts). An empty window "
    "returns no rows. "
)

_LEASE_REVIEWS = (
    "lease_reviews groups each lease's state at read time by safe category, selecting leases created "
    "in the UTC window; it does not count verdicts issued during that window. "
)

_SEAT_USAGE = (
    "seat_usage returns, per vendor account, call count and token sums, plus one row per harness with "
    "a null account for unattributed claude-code/ and codex/ usage; it covers this user's usage "
    "across all projects. Its token sums cover only calls Measurement can price; excluded_calls "
    "counts the rest. "
)

_AGENT_HOURS = (
    "agent_hours returns, per vendor account (per provider, the model name up to its first '/', when "
    "a call has no account) and for all together, agent-hours, agents, calls and token sums. Unlike "
    "seat_usage, it covers every model and its token sums include calls Measurement cannot price, so "
    "the two can differ for one window. An agent-hour is one agent in one clock hour with at least "
    "one model call, so one call counts the whole hour. agent_day_levels groups agent-days by kind of "
    "agent, by this project, another project or none, and by hours active that day. Both cover this "
    "user's agents in and outside projects. "
)

_USAGE_BY_KIND = (
    "usage_by_kind returns, per kind of work, calls, token sums, API-equivalent dollars and "
    "unpriced_calls: checkpoint (one kind; its trigger split is not available yet), document_review, "
    "chat_naming, host_access_application_review, host_access_action_review, persistent_agent, "
    "temporary_worker, other_chat and other. Here persistent_agent, temporary_worker and other_chat "
    "cover only a turn's own calls; in agent_day_levels the same kinds also include those threads' "
    "checkpoints, chat naming and reviews, so the two differ for one window. Local-model calls carry "
    "no dollars on purpose and are not counted as unpriced; External-endpoint calls with no list "
    "price are. cache_write_1h is the part of cache_write that Claude reported keeping for 1 hour, which costs "
    "more to write than the 5-minute kind; dollars already include that. A call that recorded no such split "
    "adds nothing to it, so read it as at least that much. It is null when the window ends before this "
    "install's first recorded split. "
)

_CACHE_GAPS = (
    "cache_gaps returns, per kind of thread (top_level_agent, worker, access_review, "
    "checkpoint_side), whether Claude calls would cost less on Anthropic's 1-hour prompt cache "
    "than on the 5-minute one: calls by gap since the previous call, their tokens and cache-hit "
    "shares. Its answer opens with how_to_read, which defines every field. Read one day at a time: "
    "at today's volume a cold full-day read can pass the 1.5-second deadline and be refused, so on "
    "a timeout split the day into shorter windows. A window that reaches back before checkpoint "
    "install times were saved is refused with the earliest start it can answer. "
)

#: What each ``cache_gaps`` field means. It comes with that answer, where it is needed, so the
#: tool's own schema stays small enough to reach an agent whole (#5123).
_CACHE_GAPS_HOW_TO_READ = (
    "The kinds other_chat, chat_naming, document_review and other are outside "
    "the question and have no row. Reads add up: the counts, tokens, P, P_unread, W0 and each "
    "share's numerator and denominator sum across windows, and the shares "
    "and the formula are recomputed from those sums. "
    "Gaps run from the previous recorded Claude call in the row's own "
    "sequence to this one's recording time, end to end, including the later "
    "call's run time, so calls near 5 or 60 minutes can land one bin high. "
    "A review is recorded on the requesting agent's thread, so access reviews "
    "keep their own sequence: a review is never the agent's previous call, "
    "review calls follow other reviews, and checkpoint rows stay in the "
    "thread's own sequence. The first call in the window looks back 60 "
    "minutes for a previous call in its sequence; with none there, it reads "
    "as over 60 minutes. Each row: calls by gap (under_5_min, 5_to_60_min, "
    "over_60_min); the 5_to_60_min bin split by whether an installed "
    "checkpoint fell inside the gap (checkpoint_split_5_to_60, "
    "inside/outside); fresh, cache_write and cache_read tokens per bin; "
    "target -- the 5_to_60_min calls with no checkpoint inside the gap -- "
    "with its P term, P_unread (each target call's P term less its cache "
    "read, floored at zero), W0 and one_hour_minus_five_minute, "
    "0.75*W0 - (1.25 - r)*P with r the model's read rate over input, "
    "negative meaning the 1-hour cache pays; hit share (cache read over the "
    "call's P term) for target "
    "calls and the under_5_min control, as fixed share buckets plus each "
    "share's numerator and denominator (the cache reads and the P term over "
    "the same calls) plus the target share per vendor account; and "
    "whole_turn_rows, Turn-total fallback rows counted apart and never as "
    "calls. Which cache life was in force is not reported; W0 is right under "
    "either. Weights are relative to fresh input and come from the Anthropic "
    "list rates, 1-hour write included; a Claude Code row records the alias "
    "it was called with, not the model that served it, and a target call's "
    "read may be a 1-hour read or, on the 5-minute cache, a prefix another sequence kept warm, so "
    "one_hour_minus_five_minute is given as low and high across the listed "
    "models' read rates and across P down to P_unread: high below zero means "
    "the 1-hour cache pays on every listed model and either reading. "
    "Call run time is not reported: call start is not stored for Claude "
    "Code, so no median or estimate is given. Only harness-side Claude calls "
    "count: the Claude Code harness source, or a model the catalog places on "
    "the claude-code harness, with reported token buckets; native-turn and "
    "External-endpoint rows are not counted, because the ledger's writer "
    "contract proves cache counts only for the harness, checkpoint and "
    "review writers. access_review merges the two host-access review "
    "sources; usage_by_kind keeps them separate. "
    "hour_earns_back (top_level_agent and worker) sorts the window's agents by the most the "
    "1-hour cache could have earned back of its extra write cost, (1.25 - r)*P over 0.75*W0 at "
    "the listed model that saves the most: 100_pct_or_more, 50_to_100_pct and under_50_pct, each "
    "with its number of agents and their W0. An agent that wrote nothing and had no target call "
    "is in no band. It shows whether agents of one kind pause alike. Never add a band across "
    "windows: each window sorts an agent again, so it can be counted twice or change band. Use "
    "the longest window that answers. "
    "next_call_after_idle_checkpoint (top_level_agent only: workers never get one) counts the "
    "idle checkpoints of agents on Claude Code by the time from the checkpoint's install until that "
    "agent's own next Claude usage is recorded; over_60_min includes none since. A turn recorded "
    "only as a whole-turn row counts from that row, written when the turn ends, so it can land a "
    "bin high. "
    "It covers the checkpoints installed from an hour before the window's start to an hour "
    "before its end, so each has had its full hour, and back-to-back windows add up. It differs "
    "from checkpoint_split_5_to_60, which counts calls, not checkpoints: those after a gap of 5 to "
    "60 minutes since the last recorded call, often the checkpoint's own, with checkpoints of any "
    "trigger."
)

_REVIEW_ROUNDS = (
    "review_rounds returns, per gate kind, how many attempts tasks took before they were accepted: "
    "accepted, first_round (accepted with no send-back before it), rounds_total, the rounds_ "
    "distribution (rounds_1, rounds_2, rounds_3 and rounds_4_plus, which sum to accepted), and "
    "still_open_after_send_back (sent back in the window and not accepted yet, so it sits outside "
    "that sum). A round is one attempt in the task's revision chain, so an accept-with-follow-up is "
    "new work, never another round. Gate kinds, one row each unless named otherwise: person_review and agent_review, named by who gave the "
    "acceptance; no_review, settled with no review step: the agent's or the person's own "
    "Mark done or own acceptance; "
    "workflow_gate, one row per workflow acceptance-gate step and carrying its workflow_ref, "
    "workflow_step and gate_mode (who checks it); and other, a verdict no person and no agent thread "
    "gave, whose verifier id the row names. Minutes are not available: only chat time is recorded, so "
    "this reports rounds and counts and never the time a review took, and never an estimate of it. "
)

_TOOL_RESULTS = (
    "tool_results returns, per tool, what its results cost the agent that reads them: calls, "
    "total_bytes, mean_bytes, p95_bytes and max_bytes, over_view_est, errors, size_unknown and "
    "unreadable, beside totals over the whole window. unreadable counts results whose stored "
    "metadata is not JSON: each still counts as a call, under 'unnamed', of unknown size. "
    "Rows are this user's stored tool results, biggest result total first, "
    f"at most {MAX_ROWS} tools with the rest summed into an 'other' row. Sizes "
    "are the byte counts the tool rows stored and nothing else: a result whose payload "
    "retention trimmed away no longer carries one, so it counts as size_unknown and is never "
    "counted as zero bytes, and over_view_est and the size statistics cover only results with "
    "a recorded size. over_view_est is a low estimate of the results an agent sees only as a "
    f"preview: it counts those over {HARNESS_TOOL_RESULT_BUDGET_TOKENS * 3:,} bytes, the view's "
    f"{HARNESS_TOOL_RESULT_BUDGET_TOKENS:,}-token budget at three characters to a token. Text with "
    "no spaces, such as compact JSON, is previewed from about "
    f"{HARNESS_TOOL_RESULT_BUDGET_TOKENS:,} characters and is not counted below the cut, so for a "
    "tool that returns it, 0 does not mean its results were seen whole: compare p95_bytes. "
    "p95_bytes is the nearest-rank 95th percentile of the sizes that occurred. errors counts "
    "the results the row marks failed, and a result the row does not mark succeeded. A busy "
    "install can time out over seven days: read one day at a time; every field but the mean, p95 "
    "and max adds across days. "
)

_PLAN_ACTIVITY = (
    "plan_activity counts this user's plan activity across projects: agent-days, tasks created, "
    "conductor adds, stale open tasks, owed verdicts, plan_update calls and decisions raised to the "
    "person, and the size (never the text) of what agents wrote into plan reasons, feedback, "
    "evidence, intents and person steps; its row carries the definition of each field. "
)

_LIMIT_STOPS = (
    "limit_stops returns, per subscription account on this install, each usage window (window_key and "
    "window_kind, such as five_hour or seven_day) with any reading recorded before the UTC window's "
    "end: stops (times it reached 100%), hours_at_limit (hours at 100%, until the next reading or its "
    "reset) and observations (readings inside the window; 0 means no new reading). Accounts and "
    "windows with no recorded readings are absent. "
)

_SET_ASIDE = (
    "set_aside counts events on this install that were set aside instead of waking an agent, one row "
    "per internal_event and reason with its total and its count per UTC day (days with none are "
    "absent). A kind named by an agent or person, such as a declared event type, is counted under "
    "internal_event 'declared', never by its name. An event set aside before this reading existed is "
    "named only when its stored row proves CORSIA's code chose the name; the rest count under "
    "'declared' too, so an older 'declared' total can include built-in kinds. GitHub deliveries set "
    "aside on restart replay are counted under 'webhook.github'. "
)

_STORED_MESSAGE_PRESSURE = (
    "stored_message_pressure returns the top ten stored-message sizes as a proxy for backlog not yet "
    "in a checkpoint. Its rank_limit field is 10; matching threads beyond it are omitted. Each "
    "pressure row labels whether a current installed checkpoint exists. It does not estimate the "
    "exact rendered provider tail. "
)

_RESTART_HOLDS = (
    "restart_holds gives how much a restart -- the first call after a checkpoint -- holds and how old "
    "its saved entries are, per kind of thread (temporary_worker, persistent_agent, other_chat), over "
    "checkpoints installed in the UTC window. The sizes are saved once, just after each install; "
    "counts_from is the first install this covers, and older checkpoints are not counted. not_saved "
    "counts checkpoints in the window with no saved sizes, and is null before counts_from exists. "
    "all covers every checkpoint with sizes; latest covers each chat's last one in the window, the "
    "basis for comparing weeks, and leaves out a chat whose last one is not_saved. "
    "columns names the order of each list. parts are UTF-8 "
    "bytes as the agent receives them, except kept_messages_stored: messages after the checkpoint's "
    "boundary, at their stored size at install, though long tool results reach the agent shortened. "
    "approx_tokens is bytes/4. no_size counts checkpoints whose part was not_captured or unreadable; "
    "they are never zero bytes. entries gives, per kind of saved entry, its count and bytes, split by "
    "time since the entry was last changed or reviewed (age_unknown: it changed again or was retired "
    "before the save); never_reviewed is a separate count, and those entries are in the bands too. "
    "carried is how many of the chat's checkpoints an entry has been in, edits included. "
    "Instructions and tool definitions are not in a checkpoint and not included, so the parts do not "
    "add up to a whole restart. No entry text or ids leave the read. "
)

_SCOPE_AND_LIMITS = (
    "The backend includes only this thread's user and project (seat_usage, plan_activity, "
    "agent_hours, agent_day_levels, usage_by_kind, cache_gaps, review_rounds and tool_results: user; limit_stops: the install's accounts; "
    "set_aside: the install), with no raw messages, error text, or SQL. Every metric except "
    "stored_message_pressure requires since and until as UTC ISO 8601 timestamps no more than seven "
    "days apart; agent_hours and usage_by_kind take whole hours and agent_day_levels takes 00:00:00Z. "
    "For stored_message_pressure, omit both for the full current scope or supply both to rank threads "
    "whose updated_at is in that window. On a timeout: for stored_message_pressure, supply or narrow "
    "its activity window; for agent_hours, agent_day_levels, usage_by_kind and restart_holds, narrow the "
    "window or call again in a few minutes; for other metrics, narrow the window once. A scope denial is "
    "final for this identity."
)

#: The blocks in the order the description reads.
_DESCRIPTIONS = (
    _CHECKPOINT_HEALTH,
    _LEASE_REVIEWS,
    _SEAT_USAGE,
    _AGENT_HOURS,
    _USAGE_BY_KIND,
    _CACHE_GAPS,
    _REVIEW_ROUNDS,
    _TOOL_RESULTS,
    _PLAN_ACTIVITY,
    _LIMIT_STOPS,
    _SET_ASIDE,
    _STORED_MESSAGE_PRESSURE,
    _RESTART_HOLDS,
    _SCOPE_AND_LIMITS,
)


class AuditReadTool(Tool):
    """Read one bounded metric for the current thread's user and project."""

    @property
    def name(self) -> str:
        return "audit_read"

    @property
    def description(self) -> str:
        return "".join(_DESCRIPTIONS)

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "required": ["metric"],
            "additionalProperties": False,
            "properties": {
                "metric": {"type": "string", "enum": list(AUDIT_METRICS)},
                "since": {
                    "type": "string",
                    "description": (
                        "UTC ISO 8601 inclusive start: checkpoint started_at "
                        "(restart_holds: installed_at), lease created_at, llm_usage created_at, or thread updated_at by metric."
                    ),
                },
                "until": {
                    "type": "string",
                    "description": "UTC ISO 8601 exclusive end on the same time field.",
                },
            },
        }

    async def execute(self, **kwargs: Any) -> str:
        thread_id = kwargs.pop("_thread_id", None)
        kwargs.pop("_thread_project_id", None)
        kwargs.pop("_host_access_turn_identity", None)
        # Imported here, as other tools import the api layer, so loading the tool does not load it.
        from api import usage_rollup
        from api.audit_metric_readers import READERS

        if kwargs.get("metric") in ("agent_hours", "agent_day_levels", "usage_by_kind"):
            usage_rollup.schedule_refresh()

        try:
            # The loop's own timer interrupts the read when the deadline passes, so a read whose
            # steps are slow stops near the deadline instead of running on (#4049). The timeout
            # is read from the module that owns it, so one value governs the read and its timer.
            async with interrupt_at(audit_metric_reads.TIMEOUT_SECONDS) as deadline:
                result = await run_in_db(
                    lambda: read_audit_metric(
                        thread_id,
                        None,
                        kwargs["metric"],
                        since=kwargs.get("since"),
                        until=kwargs.get("until"),
                        readers=READERS,
                        deadline=deadline,
                    )
                )
        except AuditReadError as exc:
            return json.dumps(
                {"error": exc.category, "next": exc.detail}, separators=(",", ":")
            )
        if kwargs["metric"] == "cache_gaps":
            result = {"how_to_read": _CACHE_GAPS_HOW_TO_READ, **result}
        # Spaced, not compact: the agent's view counts a long run with no space in it at one
        # token per character, so compact JSON is previewed at a third of the length.
        return json.dumps(result)
