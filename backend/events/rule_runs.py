"""``run_script`` rules: a matching event queues one run of its writer's script.

Evaluation runs inside the event's write transaction, and a script run is
async and capacity-limited, so the rule's row in ``event_route_decisions`` is
the run's durable queue. Evaluation records it ``queued`` with the run's input,
however many of its rule's runs already wait; the script runner claims it (``running``, input cleared) and settles it
(``ran`` or ``failed``, the failure's text as the reason). ``explain`` and
``list`` read that same row. A run the backend lost before it settled ends
``failed``, is never replayed, and its claim wakes the rule's owner with it. A run that can't start (a paused writer, a
rule turned off, a script or owner gone, a script registered in another scope than
the rule's) is ``skipped`` with the reason when it would start, together with every other waiting run of its rule and writer
(``SETTLE_LIMIT`` rows to a write transaction), and nothing replays on resume.

The loop guard: an event a rule-started run sends, as a printed line or through
``corsia event emit`` (``events.trace_env``), carries the ids of every rule in its causal chain (``provenance['rule_trace']``, read into
``RuleEvent.trace``), and a rule already in that chain records ``skipped:
loop`` instead of running again. No depth limit: distinct rules chain freely.
Names no connector.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from events.worker_labels import labelled_event
from events.rule_outcomes import (
    DROPPED, FAILED, QUEUED, RAN, RUN_SCRIPT, RUNNING, SKIPPED, Outcome, Rule, RuleEvent,
)

OWNER_PAUSED = "owner paused"
#: A script's or worker's owner gone, whether evaluation or the claim finds it.
OWNER_GONE = "its owner is no longer available"
LOOP = "loop"
QUEUE_FULL = "queue full"
#: Worker starts one rule may have waiting; a match past it is skipped, so a burst of
#: requests stays bounded (``events.worker_starts``). Script runs have no bound.
# No reading yet: needs the peak number of waiting worker starts per rule.
QUEUE_CAP = 50
INTERRUPTED = "the run stopped before it settled; it is not replayed"
TURNED_OFF = "the rule was turned off before its run started"
#: A script keeps the scope it was registered in. The rule tool refuses this pair when a rule
#: is written; the claim checks a stored rule again when its run would start.
SCOPE_RECOVERY = (
    "Only act in the rule's original scope. Elsewhere, leave it off and do not recreate it here. "
    "In its scope, inspect it with event_rules list. If still needed, register the script again "
    "with automation_schedule, then create the rule with event_rules using the new script id. "
    "Never resend or rerun a missed event, and do any work its item still needs by hand only "
    "in the rule's original scope."
)
OTHER_SCOPE = "its script schedule was registered in another scope; " + SCOPE_RECOVERY
_REASON_LIMIT = 500


def waiting(db: sqlite3.Connection, rule_id: str, writer: str) -> int:
    """The rule's queued worker starts, at most ``QUEUE_CAP`` read
    (``idx_event_route_decisions_rule``)."""
    return db.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM event_route_decisions "
        "WHERE rule_id=? AND thread_id=? AND outcome=? LIMIT ?)",
        (rule_id, writer, QUEUED, QUEUE_CAP),
    ).fetchone()[0]


def took(db: sqlite3.Connection, event_id: str, owner: str) -> bool:
    """Whether one of ``owner``'s own rules queued a run with the event (R24); read it once
    the event's outcomes are recorded."""
    return db.execute(
        "SELECT 1 FROM event_route_decisions WHERE event_id=? AND thread_id=? AND outcome=? LIMIT 1",
        (event_id, owner, QUEUED),
    ).fetchone() is not None


def queue(
    db: sqlite3.Connection, event: RuleEvent, matched: Iterable[Rule],
    dropped_by: Mapping[str, str],
) -> list[Outcome]:
    """Each matching ``run_script`` rule's outcome: queued with its input, dropped by
    its writer's own drop, or skipped because it is already in the event's chain."""
    outcomes = []
    for rule in (rule for rule in matched if rule.action == RUN_SCRIPT):
        writer = rule.created_by
        if writer in dropped_by:
            outcomes.append(Outcome(rule.id, writer, DROPPED,
                                    reason=f"dropped by rule {dropped_by[writer]}"))
        elif rule.id in event.trace:
            outcomes.append(Outcome(rule.id, writer, SKIPPED, reason=LOOP))
        else:
            outcomes.append(Outcome(rule.id, writer, QUEUED, run_input=json.dumps({
                "event": labelled_event({"type": f"{event.connector}.{event.event_type}", "id": event.event_id,
                          "rule_id": rule.id, "facts": dict(event.facts), "origin": event.origin,
                          **({"artifact": dict(event.artifact_ref)} if event.artifact_ref else {})}),
                "trace": [*event.trace, rule.id],
            }, ensure_ascii=False, default=str)))
    return outcomes


def queued(db: sqlite3.Connection, limit: int) -> list[Mapping[str, Any]]:
    """Up to ``limit`` queued runs, oldest first: the oldest one of each rule and writer
    whose script has no run in flight, with the rule's script and scope and whether it is
    still on. No run's input is read here.

    The work does not grow with the number of waiting rows. It seeks
    ``idx_event_route_decisions_rule`` a few times for each ``run_script`` rule and each
    writer that rule's rows name. A shipped rule's writer changes with its project's
    conductor, and runs queued for the earlier one still wait under it, so the writers
    are read from the rows rather than taken from the rule. A run is read through its
    rule, so whatever deletes a ``run_script`` rule settles or deletes its waiting runs
    in the same transaction."""
    if limit <= 0:
        return []
    return db.execute(
        # ``writers`` steps from each thread_id to the next: one seek each, not one per row.
        "WITH RECURSIVE writers(rule_id, thread_id) AS ("
        "SELECT r.id, (SELECT MIN(q.thread_id) FROM event_route_decisions q WHERE q.rule_id=r.id) "
        "FROM event_rules r WHERE r.action=? "
        "UNION ALL "
        "SELECT w.rule_id, (SELECT MIN(q.thread_id) FROM event_route_decisions q "
        "WHERE q.rule_id=w.rule_id AND q.thread_id>w.thread_id) "
        "FROM writers w WHERE w.thread_id IS NOT NULL) "
        "SELECT d.id, d.rule_id, d.thread_id, r.script_id, r.enabled, r.scope "
        "FROM writers w CROSS JOIN event_rules r ON r.id=w.rule_id "
        "LEFT JOIN automation_schedules s ON s.id=r.script_id "
        "JOIN event_route_decisions d ON d.id=("
        "SELECT q.id FROM event_route_decisions q "
        "WHERE q.rule_id=w.rule_id AND q.thread_id=w.thread_id AND q.outcome=? "
        # By (at, id), the index's own order: ordering by id alone would sort the backlog.
        "ORDER BY q.at, q.id LIMIT 1) "
        "WHERE s.running_since IS NULL ORDER BY d.id LIMIT ?", (RUN_SCRIPT, QUEUED, limit),
    ).fetchall()


#: Waiting runs one write transaction settles ``skipped`` at most; the rest take the next.
# Sized against the 1 s slow-hold line (``WRITE_TRANSACTION_SLOW_SECONDS``, ``infra.database``).
# Measured for #5022 at 1,000 rows: a hold under 0.05 s with 64 KB inputs, and at most 0.47 s a
# transaction through 100,000 waiting runs of 1 KB (load average 16 to 22).
SETTLE_LIMIT = 1000


def skip_waiting(
    db: sqlite3.Connection, rule_id: str, reason: str, *, limit: int, writer: str | None = None,
) -> int:
    """Settle ``skipped`` the oldest of one rule's waiting runs, at most ``limit`` and never
    more than ``SETTLE_LIMIT``, and return how many. With a ``writer``, only the runs queued
    under it; with none, each writer's in turn. A caller with more to settle commits and calls
    again.

    The work grows with the rows settled and the writers the rule's rows name, not with the
    runs still waiting or already settled."""
    room = max(0, min(limit, SETTLE_LIMIT))  # SQLite reads a negative LIMIT as no limit
    settled = 0
    for name in [writer] if writer is not None else _writers(db, rule_id):
        settled += db.execute(
            "UPDATE event_route_decisions SET outcome=?, reason=?, run_input=NULL WHERE id IN ("
            "SELECT id FROM event_route_decisions WHERE rule_id=? AND thread_id=? AND outcome=? "
            "ORDER BY at, id LIMIT ?)",
            (SKIPPED, reason[:_REASON_LIMIT], rule_id, name, QUEUED, room - settled),
        ).rowcount
    return settled


def _writers(db: sqlite3.Connection, rule_id: str) -> list[str]:
    """The writers the rule's rows name, one index seek each."""
    return [row[0] for row in db.execute(
        "WITH RECURSIVE writers(thread_id) AS ("
        "SELECT MIN(thread_id) FROM event_route_decisions WHERE rule_id=? "
        "UNION ALL "
        "SELECT (SELECT MIN(q.thread_id) FROM event_route_decisions q "
        "WHERE q.rule_id=? AND q.thread_id>w.thread_id) "
        "FROM writers w WHERE w.thread_id IS NOT NULL) "
        "SELECT thread_id FROM writers WHERE thread_id IS NOT NULL", (rule_id, rule_id),
    )]


def start(db: sqlite3.Connection, decision_id: int) -> dict[str, Any] | None:
    """Claim one queued run exactly once and return its input, which leaves storage with
    the claim; ``None`` if it was no longer queued."""
    row = db.execute("SELECT run_input FROM event_route_decisions WHERE id=? AND outcome=?",
                     (decision_id, QUEUED)).fetchone()
    if row is None or db.execute(
        "UPDATE event_route_decisions SET outcome=?, run_input=NULL WHERE id=? AND outcome=?",
        (RUNNING, decision_id, QUEUED),
    ).rowcount != 1:
        return None
    return json.loads(row["run_input"] or "{}")


def finish(db: sqlite3.Connection, decision_id: int, *, failed: str | None = None,
           skipped: str | None = None, note: str | None = None) -> None:
    """Settle one queued or running run: ran, failed (the reason says why) or skipped.

    ``note`` is a fact about a failed run, such as a login it lacked; it follows the
    reason, which is cut so both fit the limit."""
    outcome, reason = (SKIPPED, skipped) if skipped else (FAILED, failed) if failed else (RAN, None)
    if reason and note:
        reason = f"{reason[:max(_REASON_LIMIT - len(note) - 2, 0)]}; {note}"[:_REASON_LIMIT]
    elif reason:
        reason = reason[:_REASON_LIMIT]
    db.execute(
        "UPDATE event_route_decisions SET outcome=?, reason=?, run_input=NULL "
        "WHERE id=? AND outcome IN (?, ?)",
        (outcome, reason, decision_id, QUEUED, RUNNING),
    )


def interrupt(db: sqlite3.Connection, live: set[int]) -> list[sqlite3.Row]:
    """End each run its row says is in flight but no task of this process holds, and
    return those rows: the run's rule, owner, event and item, for whoever tells the owner."""
    ended = [row for row in db.execute(
        "SELECT id, rule_id, thread_id, event_id, connector, event_type, artifact_external_id "
        "FROM event_route_decisions WHERE outcome=? ORDER BY id", (RUNNING,),
    ).fetchall() if row["id"] not in live]
    for row in ended:
        finish(db, row["id"], failed=INTERRUPTED)
    return ended
