"""The cache_gaps report shape: folding query rows into one row per report kind.

Split from ``api/audit_cache_gaps.py`` (the measurement queries and reader) so
each file stays inside the line standard: the queries own the ledger facts and
their owners, this module owns the report's output shape and the break-even
formula's coefficients. The formula and its citations live in the queries
module's docstring; the arithmetic is here.
"""

from __future__ import annotations

from llm.list_prices import ANTHROPIC_PRICING, LIST_PRICES

#: The report's four kinds, in reporting order.
KINDS = ("top_level_agent", "worker", "access_review", "checkpoint_side")

#: The kind assignment's vocabulary onto the report kinds. Kinds outside this
#: map (``other_chat`` and the rest) are not reported: a chat thread's calls
#: are not the agent work the question asks about.
_REPORT_KIND = {
    "persistent_agent": "top_level_agent",
    "temporary_worker": "worker",
    "host_access_application_review": "access_review",
    "host_access_action_review": "access_review",
    "checkpoint": "checkpoint_side",
}

#: The 1-hour cache write relative to fresh input: an assumption, because the
#: price table (``llm.list_prices``) has no 1-hour row.
_ONE_HOUR_WRITE = 2.0
#: The formula's coefficients for each Anthropic list row, drawn from that
#: row's own 5-minute write and read rates over its input rate (the table is
#: their one owner): the write premium on writes that happen under either
#: cache life, and the rewrite-against-read saving on target calls. A Claude
#: Code row records the alias it was called with, not the model that served
#: it, so the report gives the formula across the list's rows: its lowest and
#: highest value.
_COEFFICIENTS = tuple(sorted({
    (_ONE_HOUR_WRITE - price.cache_write_per_million / price.input_per_million,
     (price.cache_write_per_million - price.cache_read_per_million) / price.input_per_million)
    for price in LIST_PRICES
    if price.source_url == ANTHROPIC_PRICING and price.cache_write_per_million is not None
    and price.cache_read_per_million is not None
}))


def _one_hour_minus_five_minute(w0: int, target_p: int, unread_p: int) -> dict[str, float]:
    """The formula's lowest and highest value across the Anthropic list rows.

    The saving runs on the whole P term (every target read was a 1-hour read)
    and on ``unread_p`` (every target read was a prefix another sequence kept
    warm on the 5-minute cache); which cache life ran is not recorded.
    """
    values = [premium * w0 - saving * p
              for premium, saving in _COEFFICIENTS for p in (target_p, unread_p)]
    return {"low": round(min(values), 2), "high": round(max(values), 2)}

#: The fixed hit-share buckets: no reads, then the share up to 1, then the
#: over-1 tail a cache read larger than the previous prompt can produce.
_SHARE_LABELS = ("0", "gt0_le_0.25", "gt0.25_le_0.5", "gt0.5_le_0.75",
                 "gt0.75_le_0.95", "gt0.95_le_1", "gt_1")

#: Gap bin names, in bin order.
_BIN_NAMES = {1: "under_5_min", 2: "5_to_60_min", 3: "over_60_min"}


def _empty_row(kind: str) -> dict:
    return {
        "kind": kind,
        "calls": {name: 0 for name in _BIN_NAMES.values()},
        "checkpoint_split_5_to_60": {"inside": 0, "outside": 0},
        "tokens": {name: {"fresh": 0, "cache_write": 0, "cache_read": 0}
                   for name in _BIN_NAMES.values()},
        "target": {"P": 0, "P_unread": 0, "W0": 0,
                   "one_hour_minus_five_minute": {"low": 0.0, "high": 0.0}},
        "hit_share": {
            "target": {"share": None, "numerator": 0, "denominator": 0,
                       "buckets": {label: 0 for label in _SHARE_LABELS}, "by_account": []},
            "control": {"share": None, "numerator": 0, "denominator": 0,
                        "buckets": {label: 0 for label in _SHARE_LABELS}},
        },
        "whole_turn_rows": 0,
        # Running totals the fold turns into the target block and shares.
        "_target_p": 0, "_unread_p": 0, "_write_sub": 0, "_writes": 0,
        "_target_reads": 0, "_control_p": 0, "_control_reads": 0,
    }


def _fold(groups: list[dict], whole: dict[str, int]) -> list[dict]:
    """Fold the finest grain into one row per report kind, zeros included.

    Every number on the row is additive across reads: a read covers at most
    one day, so a week is seven reads whose counts, P and W0 simply sum. The
    shares are the one number that is not additive, so each carries its
    numerator and denominator (cache reads and P term over the same calls):
    summed days recompute the share exactly from them.
    """
    acc = {kind: _empty_row(kind) for kind in KINDS}
    accounts: dict[tuple[str, str | None], dict] = {}
    for group in groups:
        kind = _REPORT_KIND.get(str(group["kind"]))
        if kind is None:
            continue  # other_chat and any kind the report does not name.
        row = acc[kind]
        bin_name = _BIN_NAMES[int(group["bin"])]
        row["calls"][bin_name] += int(group["calls"])
        row["tokens"][bin_name]["fresh"] += int(group["fresh_tokens"])
        row["tokens"][bin_name]["cache_write"] += int(group["cache_write_tokens"])
        row["tokens"][bin_name]["cache_read"] += int(group["cache_read_tokens"])
        if int(group["bin"]) == 2:
            split = row["checkpoint_split_5_to_60"]
            split["inside" if int(group["cp_inside"]) else "outside"] += int(group["calls"])
        row["_target_p"] += int(group["target_p"])
        row["_unread_p"] += int(group["target_unread_p"])
        row["_write_sub"] += int(group["target_write_sub"])
        row["_writes"] += int(group["cache_write_tokens"])
        row["_target_reads"] += int(group["target_reads"])
        row["_control_p"] += int(group["control_p"])
        row["_control_reads"] += int(group["control_reads"])
        for index, label in enumerate(_SHARE_LABELS):
            row["hit_share"]["target"]["buckets"][label] += int(group[f"target_bucket_{index}"])
            row["hit_share"]["control"]["buckets"][label] += int(group[f"control_bucket_{index}"])
        target_calls = int(group["target_calls"])
        if target_calls:
            account = group["vendor_account_id"]
            key = (kind, None if account is None else str(account))
            entry = accounts.setdefault(key, {"account_id": key[1], "calls": 0, "P": 0, "reads": 0})
            entry["calls"] += target_calls
            entry["P"] += int(group["target_p"])
            entry["reads"] += int(group["target_reads"])
    for kind, row in acc.items():
        target_p = row.pop("_target_p")
        unread_p = row.pop("_unread_p")
        # W0: every recorded write, less each target call's rewrite of the
        # prefix it did not read -- the writes that happen under either cache
        # life.
        w0 = row.pop("_writes") - row.pop("_write_sub")
        target_reads = row.pop("_target_reads")
        control_p = row.pop("_control_p")
        control_reads = row.pop("_control_reads")
        row["target"] = {
            "P": target_p, "P_unread": unread_p, "W0": w0,
            "one_hour_minus_five_minute": _one_hour_minus_five_minute(w0, target_p, unread_p),
        }
        for side, reads, prompt in (("target", target_reads, target_p),
                                    ("control", control_reads, control_p)):
            share = row["hit_share"][side]
            share["share"] = round(reads / prompt, 4) if prompt > 0 else None
            share["numerator"] = reads
            share["denominator"] = prompt
        by_account = sorted(
            (entry for (entry_kind, _), entry in accounts.items() if entry_kind == kind),
            key=lambda entry: (-entry["calls"], str(entry["account_id"])),
        )
        row["hit_share"]["target"]["by_account"] = [
            {"account_id": entry["account_id"], "calls": entry["calls"],
             "numerator": entry["reads"], "denominator": entry["P"],
             "share": round(entry["reads"] / entry["P"], 4) if entry["P"] > 0 else None}
            for entry in by_account
        ]
        row["whole_turn_rows"] = whole.get(kind, 0)
    return [acc[kind] for kind in KINDS]
