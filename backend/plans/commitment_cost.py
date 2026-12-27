"""Cumulative cost of one original structured-plan commitment."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from infra.packed_rows import fetch_all
from infra.turn_usage_remainder import CallModel, owes_settled_measurement, pending_measurement_counts
from plans import recording_price, service, usage_cost
from plans.node_cost import _rows_in, settle_known, sum_known

#: The release reasons that mean a try ended in failure. The one definition of
#: friction: the commitment's failed attempts and a plan row's retry count.
FAILED_RELEASES = frozenset({"failed", "review_rejected"})
#: Approved 2026-09-16: attempt 2 already reads as friction; waking on the
#: third leaves one normal retry before interrupting the parent
#: (``plans.delegation_notice``, matrix rows C1-C3).
FRICTION_WAKE_ATTEMPTS = 3


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _elapsed(nodes, now: datetime, *, stable: bool = False) -> dict[str, Any]:
    root = next((row for row in nodes if row["id"] == row["commitment_id"]), None)
    if root is None:
        raise service.PlanError("original plan commitment is unavailable")
    open_nodes = [
        row
        for row in nodes
        if row["archived_at"] is None
        and row["state"] not in service._TERMINAL_STATES
    ]
    end = now if open_nodes else max(_parse(row["updated_at"]) for row in nodes)
    start = _parse(root["created_at"])
    seconds = max(0, int((end - start).total_seconds()))
    if stable:
        # Operator names (``node_time.operator_amount``): only ended time is settled.
        return {"settled_seconds": 0 if open_nodes else seconds, "status": "in_progress" if open_nodes else "complete",
                "open_starts": [start.astimezone(timezone.utc).isoformat()] if open_nodes else []}
    return {"known": seconds, "status": "in_progress" if open_nodes else "complete"}


def _rows_by(rows, field: str) -> dict[str, list]:
    indexed: dict[str, list] = defaultdict(list)
    for row in rows:
        indexed[str(row[field])].append(row)
    return dict(indexed)


def _attempt_summary(rows) -> dict[str, int]:
    terminal_failures = {
        max(
            (row for row in rows if row["node_id"] == node_id),
            key=lambda row: row["attempt_ordinal"],
        )["id"]
        for node_id in {
            row["node_id"] for row in rows if row["node_state"] == "failed"
        }
    }
    return {
        "total": len(rows),
        "failed": sum(
            row["release_reason"] in FAILED_RELEASES
            or (
                row["id"] in terminal_failures
                and row["release_reason"] not in FAILED_RELEASES
            )
            for row in rows
        ),
        "correction": sum(bool(row["is_correction"]) for row in rows),
        "delegated": sum(
            not row["is_correction"]
            and row["parent_plan_id"] is not None
            and row["commitment_id"] != row["node_id"]
            for row in rows
        ),
    }


def _unmeasured_calls(owed: list, pending: Mapping[str, Counter[CallModel]]) -> Counter[CallModel]:
    """Rows no total can include, counted per row rather than per Turn, by the model each ran on.

    A Turn is many provider calls, each its own ledger row. Asking whether a
    Turn has *any* row would call a Turn measured while one of its calls is
    still a pending receipt, and present a total that is complete-looking and
    short; so each measurement the ledger owes this commitment counts as one
    unknown, whichever Turn holds it. A settled Turn bound here holding
    neither a row nor a receipt for it has no measurement at all, and counts
    as one. Every one leaves the tokens unknown; one on a model with no API
    price could never add dollars, so it leaves those exact.
    """
    calls = Counter(CallModel(str(row["model"] or ""), row["context_manifest_id"]) for row in owed)
    for turn_calls in pending.values():
        calls.update(turn_calls)
    return calls


def _load(
    commitment_ids: list[str], *, db, pending: Mapping[str, dict[str, Counter[CallModel]]] | None = None,
) -> dict[str, Any]:
    marks = ",".join("?" for _ in commitment_ids)
    params = tuple(commitment_ids)
    roots = db.execute(
        f"""SELECT id,commitment_id FROM plan_nodes
            WHERE id IN ({marks})""",
        params,
    ).fetchall()
    valid = {
        str(row["id"])
        for row in roots
        if row["id"] == row["commitment_id"]
    }
    missing = set(commitment_ids) - valid
    if missing:
        raise service.PlanError("commitment id must name the original obligation")

    nodes = fetch_all(
        db, f"""SELECT * FROM plan_nodes
            WHERE commitment_id IN ({marks}) ORDER BY commitment_id,created_at,id""",
        params,
    )
    # Bounded to the commitments' own tasks: a Turn is bound to the attempt's
    # node, and that node's commitment never changes after the binding, so the
    # plan_node_id condition removes no row the first one keeps -- it lets the
    # read seek idx_active_turns_plan_node instead of visiting every Turn.
    # Numbered parameters name the id list in both places, so the statement
    # binds each id once, as every other read here does.
    numbered = ",".join(f"?{position}" for position in range(1, len(params) + 1))
    turns = fetch_all(
        db, f"""SELECT id,status,model,context_manifest_id,plan_commitment_id FROM active_turns
            WHERE plan_commitment_id IN ({numbered})
              AND plan_node_id IN (SELECT id FROM plan_nodes WHERE commitment_id IN ({numbered}))""",
        params,
    )
    attempts = fetch_all(
        db, f"""SELECT a.*,n.state AS node_state,n.commitment_id,p.parent_plan_id,
                   EXISTS (
                     SELECT 1 FROM plan_node_events e
                     WHERE e.node_id=a.node_id AND e.event='correction_created'
                   ) AS is_correction
            FROM plan_node_attempts a
            JOIN plan_nodes n ON n.id=a.node_id
            JOIN plans p ON p.id=n.plan_id
            WHERE n.commitment_id IN ({marks})
            ORDER BY n.commitment_id,a.selected_at,a.id""",
        params,
    )
    # What the ledger still owes is read before what it holds, and that order
    # is the guarantee: the projection writing a call's row deletes its receipt
    # in the same transaction, so one committing between these two reads is
    # briefly counted unknown by a row that covers it -- never missed by both
    # and reported short. A caller that priced the ledger already passes the
    # receipts it read before that (``usage_cost.priced_with_pending``). A
    # receipt is owed by its own call's binding, which names an attempt, so a
    # commitment never selected is owed none and a plan of idle work costs no
    # read.
    if pending is None:
        pending = pending_measurement_counts(db, commitment_ids) if attempts else {}
    # One row per commitment and Turn, not per call.
    usage = usage_cost.stored_tokens(
        db, "plan_commitment_id", list(params), ("turn_id",),
        f"""SELECT plan_commitment_id,turn_id,{usage_cost.USAGE_TOKENS} FROM llm_usage
            WHERE plan_commitment_id IN ({{marks}})
            GROUP BY plan_commitment_id,turn_id""",
        lambda connection, sql, ids: fetch_all(
            connection, sql.format(marks=",".join("?" for _ in ids)), tuple(ids)),
    )
    return {
        "nodes": _rows_by(nodes, "commitment_id"),
        "usage": _rows_by(usage, "plan_commitment_id"),
        "turns": _rows_by(turns, "plan_commitment_id"),
        "attempts": _rows_by(attempts, "commitment_id"),
        "effort": _user_effort(db, marks, params),
        "pending": pending,
    }


def _user_effort(db, marks: str, params: tuple) -> dict[str, int]:
    """The plan actions the user took, per commitment."""
    return {
        str(row["commitment_id"]): int(row["count"])
        for row in db.execute(
            f"""SELECT COALESCE(
                       json_extract(result_json,'$.node.commitment_id'),
                       json_extract(result_json,'$.commitment_id'),
                       json_extract(result_json,'$.correction.commitment_id')
                     ) AS commitment_id,
                     COUNT(*) AS count
                FROM plan_mutation_receipts
                WHERE actor_id LIKE 'user:%'
                  AND commitment_id IN ({marks})
                GROUP BY commitment_id""",
            params,
        ).fetchall()
    }


def project_many(
    commitment_ids,
    *,
    db=None,
    now: datetime | None = None,
    ledger: usage_cost.Ledger | None = None,
    stable: bool = False,
) -> dict[str, dict[str, Any]]:
    """Aggregate many commitments with a bounded query count.

    ``ledger`` is ``usage_cost.priced_with_pending`` of every one of ``commitment_ids`` when
    the caller already priced the ledger (``usage_cost.amount``); None reads it here.
    """

    ids = sorted({str(value) for value in commitment_ids})
    if not ids:
        return {}
    clock = now or datetime.now(timezone.utc)
    with service._connection(db) as connection:
        loaded = _load(ids, db=connection, pending=None if ledger is None else ledger.pending)
        dollars = (
            usage_cost.usage_dollars(connection, {"plan_commitment_id": ids})["plan_commitment_id"]
            if ledger is None else ledger.dollars
        )
        prices = recording_price.GapPrices(connection, _rows_in)
        recording_failures = prices.commitment_failures(ids)
        # Every call no total can include, per commitment, so all their models are judged in one read.
        unmeasured: dict[str, Counter[CallModel]] = {}
        for commitment_id in ids:
            turns = loaded["turns"].get(commitment_id, [])
            measured = {row["turn_id"] for row in loaded["usage"].get(commitment_id, [])
                        if row["turn_id"] is not None}
            pending = loaded["pending"].get(commitment_id, {})
            unmeasured[commitment_id] = _unmeasured_calls([
                row for row in turns
                if owes_settled_measurement(str(row["id"]), row["status"], measured, pending)
            ], pending)
        unpriced = prices.unpriced_models(call for calls in unmeasured.values() for call in calls)
        result = {}
        for commitment_id in ids:
            nodes = loaded["nodes"].get(commitment_id, [])
            usage = loaded["usage"].get(commitment_id, [])
            priced = usage_cost.amount(dollars, commitment_id)
            turns = loaded["turns"].get(commitment_id, [])
            attempts = loaded["attempts"].get(commitment_id, [])
            calls = unmeasured[commitment_id]
            failures = recording_failures.get(commitment_id, (0, 0))
            result[commitment_id] = settle_known({
                "commitment_id": commitment_id,
                "attempts": _attempt_summary(attempts),
                "tokens": {
                    "known": sum_known(row["tokens"] for row in usage),
                    "unknown_rows": (
                        sum(row["unknown_tokens"] for row in usage)
                        + calls.total()
                    ),
                },
                "model_cost_usd": {
                    "known": priced["known"],
                    "unknown_rows": priced["unknown_rows"]
                    + sum(count for call, count in calls.items() if call not in unpriced),
                },
                # Calls that began but could not be recorded: a defect, so no
                # total presented here is silently short. The priceable count
                # is the share whose call could have had a price; only that
                # share can hide dollars.
                "usage_recording_failures": failures[0],
                "priceable_recording_failures": failures[1],
                "elapsed_seconds": _elapsed(nodes, clock, stable=stable),
                "user_effort": {
                    "known_plan_actions": loaded["effort"].get(commitment_id, 0),
                    "status": "partial",
                },
            }, turns=len(turns))
        return result


def project(
    commitment_id: str,
    *,
    db=None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Aggregate each durable usage/attempt row exactly once by commitment id."""

    return project_many([commitment_id], db=db, now=now)[commitment_id]
