"""The one line each comment side run logs when it ends, and the spend it reports.

``page`` is the page task's node id, the page claim's key. A run refused as over the window logs
``start_case=warm_fork_over_window``; the run that starts on that page once the agent's chat has been summarized
logs the same ``page`` with ``after=warm_fork_over_window`` (``core.side_run_after_summary``). Joining the two
says how many refused runs started later, and how many of those ended well."""

from __future__ import annotations

import logging
import time
from collections import Counter

from core import side_run_after_summary
from core.comment_side_run_state import _spend, _start_case, _start_mode, _started

# The runtime's logger, so this line stays under the same name as the runtime's other lines.
logger = logging.getLogger("core.comment_side_run_runtime")

# The four disjoint token buckets a call reports (core.measurement_token_contract.TOKEN_BUCKETS), in end-line order.
_TOKEN_KEYS = ("prompt_tokens", "completion_tokens", "cache_read_tokens", "cache_creation_tokens")


def log_end(db, fork_id: str, outcome: str) -> None:
    """One INFO line per side run, read before its end changes what it was given: how it ended, whether a
    person's or only agents' items started it, whether it started (``start_case``: the case that stopped it),
    how long it ran, how many
    items it was given, and its spend as recorded on the agent (not the page task), cache reads and writes
    included. cost_usd is - when no call recorded a cost (a
    subscription seat), and 0.000000 only when calls recorded a zero (a local model)."""
    batches = db.execute("SELECT author_kind, item_count FROM doc_feedback_batches WHERE given_run=?",
                         (fork_id,)).fetchall()
    claim = db.execute("SELECT node_id FROM doc_page_claims WHERE fork_id=?", (fork_id,)).fetchone()
    started, spend = _started.get(fork_id), _spend.get(fork_id) or Counter()
    logger.info(
        "comment side run end fork_id=%s outcome=%s trigger=%s start=%s start_case=%s seconds=%s "
        "items=%d tokens_in=%d tokens_out=%d tokens_cached=%d tokens_cache_write=%d calls=%d cost_usd=%s "
        "page=%s after=%s",
        fork_id, outcome, "person" if any(row["author_kind"] == "user" for row in batches) else "agent",
        _start_mode.get(fork_id, "-"), _start_case.get(fork_id) or "-",
        "-" if started is None else round(time.monotonic() - started), sum(int(row["item_count"]) for row in batches),
        *(spend[key] for key in _TOKEN_KEYS), spend["calls"],
        f"{spend['cost_micro_usd'] / 1_000_000:.6f}" if spend["costed"] else "-",
        "-" if claim is None else claim["node_id"], side_run_after_summary.after(fork_id) or "-",
    )


def add_spend(fork_id: str, measured: dict) -> None:
    """Count one call's measured spend toward its side run's end line."""
    spend = _spend.setdefault(fork_id, Counter())
    spend["calls"] += 1
    for key in _TOKEN_KEYS:
        spend[key] += int(measured.get(key) or 0)
    if measured.get("cost_usd") is not None:
        spend["costed"] += 1
        spend["cost_micro_usd"] += round(float(measured["cost_usd"]) * 1_000_000)
