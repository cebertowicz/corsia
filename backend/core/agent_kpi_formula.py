"""Evaluate declared KPI formulas over selected event rows."""
from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime
from functools import partial
from typing import Any, Mapping, Sequence

from core.agent_kpi_operands import SUPPRESSED, Event, attribute, day_of, distinct, select

_LABEL_ORDER = {"Reported by another agent": 0, "Self-reported": 1, "Imported": 2,
                "Corroborated": 3, "Observed": 4}


def _in_bucket(rows: Sequence[Event], start: datetime, end: datetime, version: str | None) -> list[Event]:
    return [row for row in rows if start <= row.ts < end and (version is None or (row.version or "") == version)]


def _version_ok(row: Event, version: str | None) -> bool:
    return version is None or (row.version or "") == version


def _in_day_bucket(rows: Sequence[Event], day_attr: str, days: tuple[date, date],
                   version: str | None) -> list[Event]:
    """Rows whose declared local day falls in the period, whatever their source time says.

    A row whose day holds something unparseable stays in the read rather than vanishing from it; the
    formula that sees it reads that key as unknown.
    """
    result = []
    for row in rows:
        if not _version_ok(row, version):
            continue
        day = day_of(row, day_attr)
        if day is None or days[0] <= day < days[1]:
            result.append(row)
    return result


def _bucketed(rows: Sequence[Event], start: datetime, end: datetime, version: str | None,
              day_attr: str | None, days: tuple[date, date] | None) -> list[Event]:
    """The rows of one period: by the viewer's local dates when the operand names its own day."""
    if day_attr is None or days is None:
        return _in_bucket(rows, start, end, version)
    return _in_day_bucket(rows, day_attr, days, version)


def _position(day_attr: str | None, row: Event) -> tuple[Any, datetime] | None:
    """Where a row sits in a level series: its declared day then its source time, or its time alone.

    None when the declared day holds no readable date, so an unparseable day is never ranked.
    """
    if day_attr is None:
        return (row.ts, row.ts)
    day = day_of(row, day_attr)
    return None if day is None else (day, row.ts)


def _seen_before(day_attr: str | None, rows: Sequence[Event], since: Any) -> bool:
    """Whether a row sits before the period, unreadable days aside."""
    for row in rows:
        spot = _position(day_attr, row)
        if spot is not None and spot[0] < since:
            return True
    return False


def group_members(rows: Sequence[Event], keys: Sequence[str],
                  version: str | None) -> dict[tuple[Any, ...], list[Event]]:
    """A level's grouping of ``rows`` in ``version`` (None: every version) by its ``per`` keys."""
    grouped: dict[tuple[Any, ...], list[Event]] = {}
    for row in rows:
        if _version_ok(row, version):
            grouped.setdefault(_key(row, keys), []).append(row)
    return grouped


def _key(row: Event, keys: Sequence[str]) -> tuple[Any, ...]:
    return tuple(attribute(row, key) for key in keys)


def _coverage(spec: Mapping[str, Any], numerator: Sequence[Event], selected: Mapping[str, Sequence[Event]],
              coverage_rows: Callable[[Sequence[Event]], Sequence[Event]]) -> dict[str, int] | None:
    coverage = spec.get("coverage")
    if not coverage:
        return None
    key = coverage["by"]
    universe = coverage_rows(selected["coverage_of"])
    labels = coverage_rows(selected["coverage_labelled"]) if coverage.get("labelled") else numerator
    eligible = {attribute(row, key) for row in universe} - {None, ""}
    labelled = {attribute(row, key) for row in labels} - {None, ""}
    return {"n": len(eligible), "k": len(eligible & labelled)}


def _labels(rows: Sequence[Event]) -> tuple[str | None, dict[str, int]]:
    mix = dict(Counter(row.label for row in rows))
    weakest = min(mix, key=lambda label: _LABEL_ORDER.get(label, 0)) if mix else None
    return weakest, mix


def prepare(spec: Mapping[str, Any], facts: Sequence[Event]) -> dict[str, list[Event]]:
    """Select each operand once for all periods and versions.

    Only a ``level`` numerator keeps a pick that fails ``where`` as a placeholder.
    """
    operands = {"num": spec["num"], "den": spec.get("den", {})}
    coverage = spec.get("coverage") or {}
    operands.update({"coverage_of": coverage.get("of", {}), "coverage_labelled": coverage.get("labelled", {})})
    return {name: select(operand, facts, keep_suppressed=(name == "num" and spec.get("formula") == "level"))
            for name, operand in operands.items()}


def _add(values: Sequence[Any]) -> tuple[Any, int]:
    """The sum of the known values (None when none is known), and how many are unknown."""
    missing = sum(value is None for value in values)
    return (sum(value for value in values if value is not None) if missing < len(values) else None), missing


def cost_ids(spec: Mapping[str, Any], selected: Mapping[str, Sequence[Event]]) -> set[str]:
    """The thread ids a KPI's ``cost_of`` operand names, for the caller to price once per request."""
    num = spec.get("num")
    key = num.get("cost_of") if isinstance(num, Mapping) else None
    return {ident for row in selected.get("num", ()) if key and (ident := attribute(row, key))}


def _cost(num_spec, numerator, costs) -> tuple[Any, int]:
    """Each event's thread cost; an event without its attribute, or whose thread isn't priced, is unknown."""
    return _add([costs.get(ident) if (ident := attribute(row, num_spec["cost_of"])) else None
                 for row in numerator])


def _count(spec, numerator, selected, builtins, in_bucket, coverage, n, unknown, costs):
    num_builtin = builtins.get(spec["num"].get('builtin'))
    value = num_builtin.value if num_builtin else len(numerator)
    if "cost_of" in spec["num"]:
        value, missing = _cost(spec["num"], numerator, costs)
        unknown += missing
    if coverage:
        n = coverage["n"]
    return value, n, unknown


def _ratio(spec, numerator, selected, builtins, in_bucket, coverage, n, unknown, costs):
    num_spec = spec["num"]
    num_builtin = builtins.get(num_spec.get('builtin'))
    den_spec = spec["den"]
    den_builtin = builtins.get(den_spec.get('builtin'))
    denominator = distinct(in_bucket(selected["den"]), den_spec.get("distinct"))
    n = den_builtin.n if den_builtin else len(denominator)
    divisor = den_builtin.value if den_builtin else len(denominator)
    if den_builtin:
        unknown += den_builtin.unknown
    total = num_builtin.value if num_builtin else float(len(numerator))
    if "sum" in num_spec:
        total, missing = _add([attribute(row, num_spec["sum"]) for row in numerator])
        unknown += missing
    if "cost_of" in num_spec:
        total, missing = _cost(num_spec, numerator, costs)
        unknown += missing
    return (total / divisor if divisor and total is not None else None), n, unknown


def _rate_per_run(spec, numerator, selected, builtins, in_bucket, coverage, n, unknown, costs):
    num_builtin = builtins.get(spec["num"].get('builtin'))
    run_builtin = builtins.get('runs')
    n = run_builtin.value if run_builtin else 0
    total = num_builtin.value if num_builtin else len(numerator)
    if run_builtin:
        unknown += run_builtin.unknown
    return (total / n if n and total is not None else None), n, unknown


def _share(spec, numerator, selected, builtins, in_bucket, coverage, n, unknown, costs):
    num_spec = spec["num"]
    values = num_spec["values"]
    return (sum(attribute(row, num_spec["attr"]) in values for row in numerator) / n if n else None), n, unknown


def _percentile(spec, numerator, selected, builtins, in_bucket, coverage, n, unknown, costs):
    num_spec = spec["num"]
    values = sorted(attribute(row, num_spec["attr"]) for row in numerator if attribute(row, num_spec["attr"]) is not None)
    unknown = n - len(values)
    return (values[max(0, math.ceil(num_spec["p"] / 100 * len(values)) - 1)] if values else None), n, unknown


def _level(spec, numerator, selected, builtins, in_bucket, coverage, n, unknown, costs, *,
           day_attr: str | None, since: Any, version: str | None,
           members: Mapping[tuple[Any, ...], list[Event]] | None = None):
    """Each key's newest value in the period, summed, and what could not be known about it.

    The newest row in a group is its top. Four readings give that group no value and count one unknown:
    a tie at the top with differing sums (conflicted, and the key is named), a group whose top was
    suppressed (a pick that failed ``where``, such as a withdrawn revision, which no older day or revision
    replaces), a group whose day
    holds no readable date, and a group seen before this period but not in it (never carried forward and
    never 0). ``n`` counts the groups with a candidate, so min_n reads the same as elsewhere.

    Returns value, n, unknown, plus the oldest source time among the tops used and the conflicted keys.
    ``members`` is the version's grouping of every selected numerator row, which a multi-period read
    computes once; without it this call groups them itself, with the same result.
    """
    num_spec = spec["num"]
    keys = list(num_spec.get("per") or [])
    inside: dict[tuple[Any, ...], list[Event]] = {}
    for row in numerator:
        inside.setdefault(_key(row, keys), []).append(row)
    if members is None:
        members = group_members(selected["num"], keys, version)
    contributions: list[Any] = []
    conflicted: list[list[Any]] = []
    as_of: datetime | None = None
    known, unknown = 0, 0
    for key, rows in members.items():
        if key not in inside:
            # Seen before this period and not in it: unknown, never the older value and never 0.
            unknown += _seen_before(day_attr, rows, since)
            continue
        known += 1
        spots: list[tuple[tuple[Any, datetime], Event]] = []
        for row in inside[key]:
            spot = _position(day_attr, row)
            if spot is not None:
                spots.append((spot, row))
        if len(spots) != len(inside[key]):
            unknown += 1  # a candidate here holds a day that can't be read, so the key says nothing
            continue
        top = max(spot for spot, _ in spots)
        ties = [row for spot, row in spots if spot == top]
        if any(row.attrs.get(SUPPRESSED) for row in ties):
            unknown += 1  # the top of this key was suppressed rather than a value
            continue
        sums = {attribute(row, num_spec["sum"]) for row in ties}
        if len(sums) > 1:
            unknown += 1
            conflicted.append(list(key))
            continue
        contributions.append(next(iter(sums)))
        stamp = min(row.ts for row in ties)
        as_of = stamp if as_of is None or stamp < as_of else as_of
    total, missing = _add(contributions)
    return total, known, unknown + missing, as_of.isoformat() if as_of else None, conflicted


# The one list of KPI formulas and the fields each reads: sync refuses a KPI that `unfit`
# names, and evaluate reads such a stored KPI as not tracked.
_FORMULAS: dict[str, tuple[Callable[..., tuple[Any, ...]], tuple[str, ...]]] = {
    "count": (_count, ()), "ratio": (_ratio, ("den",)), "rate_per_run": (_rate_per_run, ()),
    "share": (_share, ("num.attr", "num.values")), "percentile": (_percentile, ("num.attr", "num.p")),
    "level": (_level, ("num.sum",))}
FORMULAS = tuple(_FORMULAS)


def _has(spec: Mapping[str, Any], field: str) -> bool:
    holder, _, key = field.rpartition(".")
    owner = spec.get(holder) if holder else spec
    return isinstance(owner, Mapping) and key in owner and (key not in ("num", "den") or isinstance(owner[key], Mapping))


def _cost_of_problem(spec: Mapping[str, Any]) -> str | None:
    """Why a ``cost_of`` operand can't be computed where it sits, or None."""
    coverage = spec.get("coverage")
    places = {"num": spec.get("num"), "den": spec.get("den")}
    places.update({f"coverage.{key}": coverage.get(key) for key in ("of", "labelled")} if isinstance(coverage, Mapping) else {})
    for place, operand in places.items():
        if not isinstance(operand, Mapping) or "cost_of" not in operand:
            continue
        if place != "num":
            return f"cost_of is allowed only on num, not {place}; move it to num or remove it"
        if spec.get("formula") not in ("ratio", "count"):
            return "cost_of needs formula ratio or count; change the formula or remove cost_of"
        if "sum" in operand or "builtin" in operand:
            return "cost_of can't be combined with sum or builtin; keep one of them"
        if not isinstance(operand["cost_of"], str) or not operand["cost_of"]:
            return "cost_of needs the name of the event attribute that holds a thread id"
    return None


def unfit(spec: Mapping[str, Any]) -> str | None:
    """Why evaluate cannot compute this KPI, or None."""
    formula = spec.get("formula")
    if formula is None:
        return f"has no formula; add one of {', '.join(FORMULAS)} as its formula"
    if formula not in _FORMULAS:
        return f'formula "{formula}" is not one of {", ".join(FORMULAS)}; use one of them'
    missing = [field for field in ("num", "min_n", *_FORMULAS[formula][1]) if not _has(spec, field)]
    if missing:
        return f"formula {formula} needs {', '.join(missing)}; add {'it' if len(missing) == 1 else 'them'}"
    if "den" in spec and not isinstance(spec["den"], Mapping):
        return "den is empty or not a mapping; give it an event or a builtin, or remove it"
    return _cost_of_problem(spec)


def _not_tracked(reason: str) -> dict[str, Any]:
    return {'value': None, 'n': 0, 'coverage': None, 'label': None, 'label_mix': {},
            'unknown': 0, 'status': 'not tracked', 'reason': reason, 'partial': False}


def unfit_answer(problem: str) -> dict[str, Any]:
    """The not-tracked answer for a KPI that ``unfit`` names ``problem`` for, a new dictionary each call."""
    return _not_tracked(f"{problem} in the measures file, then run measure_sync")


def day_attr_of(spec: Mapping[str, Any]) -> str | None:
    """The attribute a ``level`` KPI reads its period's local day from, if it names one."""
    return spec["num"].get("day") if spec["formula"] == "level" else None


def preflight(spec: Mapping[str, Any], builtins: Mapping[str, Any], days: tuple[date, date] | None) -> dict[str, Any] | None:
    """The not-tracked answer a fit KPI gets before any row is read, or None to go on."""
    day_attr = day_attr_of(spec)
    if day_attr is not None and days is None:
        return _not_tracked(f"level reads its period by the local dates of attribute {day_attr}, which this read "
                            "did not supply; ask for it with the viewer's timezone")
    needed = [op['builtin'] for op in (spec["num"], spec.get('den', {})) if 'builtin' in op]
    if spec["formula"] == 'rate_per_run' and 'runs' in builtins:
        needed.append('runs')
    reason = next((builtins[name].reason for name in needed if builtins[name].reason), None)
    return _not_tracked(reason) if reason else None


def _runner(formula: str, day_attr: str | None, days: tuple[date, date] | None, *, start: datetime,
            version: str | None,
            members: Mapping[tuple[Any, ...], list[Event]] | None) -> Callable[..., tuple[Any, ...]]:
    """The formula's function, with a level's period, day attribute, version and grouping bound."""
    if formula != "level":
        return _FORMULAS[formula][0]
    # A level needs the period itself to see a key it observed earlier, and the day it reads when set.
    since: Any = days[0] if day_attr is not None and days is not None else start
    return partial(_level, day_attr=day_attr, since=since, version=version, members=members)


def assemble(spec: Mapping[str, Any], selected: Mapping[str, Sequence[Event]], builtins: Mapping[str, Any],
             thread_costs: Mapping[str, float | None], days: tuple[date, date] | None, *, start: datetime,
             version: str | None, bucket: Callable[[Sequence[Event]], Sequence[Event]],
             coverage_rows: Callable[[Sequence[Event]], Sequence[Event]], any_activity: Callable[[], bool],
             members: Mapping[tuple[Any, ...], list[Event]] | None = None) -> dict[str, Any]:
    """One KPI's result for one period and version: the one place formula semantics live.

    ``evaluate`` and the route's per-KPI read (``agent_kpi_eval.KpiRead``) both end here and differ only in
    how they find a period's rows: ``bucket`` picks an operand's rows (by the viewer's local day when the
    operand names its own), ``coverage_rows`` picks a coverage operand's rows by time, ``any_activity``
    says whether the declaring owner was active in the period (asked only when a count needs it), and
    ``members`` is a level's version grouping of every selected row when the caller has it already.
    """
    formula = spec["formula"]
    num_spec = spec["num"]
    day_attr = day_attr_of(spec)
    raw_num = bucket(selected["num"])
    numerator = distinct(raw_num, num_spec.get("distinct"))
    coverage = _coverage(spec, raw_num, selected, coverage_rows)
    num_builtin = builtins.get(num_spec.get('builtin'))
    n = num_builtin.n if num_builtin else len(numerator)
    unknown = num_builtin.unknown if num_builtin else 0
    runner = _runner(formula, day_attr, days, start=start, version=version, members=members)
    outcome = runner(spec, numerator, selected, builtins, bucket, coverage, n, unknown, thread_costs)
    value, n, unknown = outcome[0], outcome[1], outcome[2]
    label, label_mix = _labels(numerator)
    if num_builtin:
        label, label_mix = 'Observed', {'Observed': num_builtin.n}
    no_activity = formula == "count" and not num_builtin and not numerator and not any_activity()
    too_few = n < spec["min_n"] or no_activity
    # The raw count, for judging a lower-is-better count below min_n (its n counts a base, not these rows).
    count = value if formula == "count" and not no_activity else None
    # A level period is only as fresh as its oldest top, and a conflicted key is named rather than hidden.
    extra = {"as_of": outcome[3], "conflicted": outcome[4]} if formula == "level" else {}
    return {"value": None if too_few else value, "count": count, "n": n, "coverage": coverage,
            "label": label, "label_mix": label_mix, "unknown": unknown,
            "status": "too few" if too_few else "ok", "partial": bool(unknown), **extra}


def evaluate(spec: Mapping[str, Any], facts: Sequence[Event], start: datetime, end: datetime,
             version: str | None = None, builtins: Mapping[str, Any] | None = None,
             selected: Mapping[str, Sequence[Event]] | None = None,
             thread_costs: Mapping[str, float | None] | None = None,
             days: tuple[date, date] | None = None) -> dict[str, Any]:
    """Compute one KPI in a period and optional version; None selects all versions.

    Only tests call this, as the plain reference the page's read (``agent_kpi_eval.KpiRead``) must equal.

    ``thread_costs`` maps a thread id to its priced cost (None: unpriced), for a ``cost_of`` operand.
    ``days`` is the period's local first day and its local end day (exclusive) in the viewer's zone, for
    an operand that names its own day; without it such a KPI is not tracked rather than read as a time bucket.
    """
    problem = unfit(spec)
    if problem:
        return unfit_answer(problem)
    builtins = builtins or {}
    refused = preflight(spec, builtins, days)
    if refused:
        return refused
    day_attr = day_attr_of(spec)
    return assemble(
        spec, selected if selected is not None else prepare(spec, facts), builtins, thread_costs or {}, days,
        start=start, version=version,
        bucket=partial(_bucketed, start=start, end=end, version=version, day_attr=day_attr, days=days),
        coverage_rows=partial(_in_bucket, start=start, end=end, version=version),
        any_activity=lambda: any(start <= row.ts < end and (version is None or (row.version or "") == version)
                                 and row.attrs.get("_declared_by_owner", False) for row in facts))
