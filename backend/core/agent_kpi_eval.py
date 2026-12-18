"""Per-KPI evaluation accelerators for the agent-KPI read (#3210).

``KpiRead`` buckets one fitted KPI's selected facts once, so every period and workflow version
reads from those buckets instead of re-scanning the facts per call the way ``evaluate`` does.
``ActivityIndex`` answers the per-period activity check by lookup over sorted times. Each result
equals the ``evaluate`` call it replaces, on the same selected rows; ``evaluate`` stays in
``agent_kpi_formula`` as the reference and the unfit-KPI fallback.
"""
from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable
from datetime import date, datetime
from functools import partial
from typing import Any, Mapping, Sequence

from core.agent_kpi_formula import _FORMULAS, _key, _labels, _level, _not_tracked, _version_ok
from core.agent_kpi_operands import Event, attribute, day_of, distinct

class ActivityIndex:
    """Declared-owner activity times by workflow version, so the per-period activity check is
    a lookup instead of a scan of every fact on every call (#3210).

    Answers exactly what ``evaluate``'s ``any_activity`` asks: whether any fact declares owner
    activity in ``[start, end)`` under the same version rule.
    """

    def __init__(self, facts: Sequence[Event]):
        self._all: list[datetime] = []
        self._by_version: dict[str, list[datetime]] = {}
        for row in facts:
            if row.attrs.get("_declared_by_owner", False):
                self._all.append(row.ts)
                self._by_version.setdefault(row.version or "", []).append(row.ts)
        self._all.sort()
        for times in self._by_version.values():
            times.sort()

    def any(self, start: datetime, end: datetime, version: str | None) -> bool:
        times = self._all if version is None else self._by_version.get(version or "", [])
        index = bisect_left(times, start)
        return index < len(times) and times[index] < end


class KpiRead:
    """One fitted KPI's facts bucketed once, then evaluated per period and version (#3210).

    ``evaluate`` recomputes, on every period × version call, what depends only on the KPI and
    the read's windows: each operand's period buckets, a level's version grouping of all
    selected rows, and the activity check. This keeps those computations once per KPI and
    serves every period and version from them; each result equals the ``evaluate`` call it
    replaces, on the same selected rows.
    """

    def __init__(self, spec: Mapping[str, Any], windows: Sequence[tuple[datetime, datetime]],
                 day_windows: Sequence[tuple[date, date]], selected: Mapping[str, Sequence[Event]],
                 activity: ActivityIndex):
        self.spec = spec
        self.formula = spec["formula"]
        self.num_spec = spec["num"]
        self.day_attr = self.num_spec.get("day") if self.formula == "level" else None
        self.selected = selected
        self.activity = activity
        self._windows = windows
        self._day_windows = day_windows
        # Buckets per operand by list identity, then by (period, version rule); rows keep their
        # original order inside every bucket, exactly as _bucketed leaves them.
        self._buckets: dict[int, dict[tuple[int, str], list[Event]]] = {}
        self._day_buckets: dict[int, dict[tuple[int, str], list[Event]]] = {}
        for rows in selected.values():
            if rows:
                self._buckets[id(rows)] = self._group(rows, windows, False)
                if self.day_attr is not None:
                    self._day_buckets[id(rows)] = self._group(rows, day_windows, True)
        self._members: dict[str | None, Mapping[tuple[Any, ...], list[Event]]] = {}

    def _group(self, rows: Sequence[Event], windows: Sequence[tuple[Any, Any]],
               by_day: bool) -> dict[tuple[int, str], list[Event]]:
        """Buckets by (period, version rule): "*" for any version, "" for unversioned rows,
        and one per version value; a row's day-attr reading joins every period when its day
        cannot be read, as _in_day_bucket keeps it."""
        grouped: dict[tuple[int, str], list[Event]] = {}
        for row in rows:
            if by_day:
                day = day_of(row, self.day_attr)
                spots = [index for index, (first, last) in enumerate(windows)
                         if day is None or first <= day < last]
            else:
                spots = [index for index, (start, end) in enumerate(windows)
                         if start <= row.ts < end]
            version = row.version or ""
            for index in spots:
                grouped.setdefault((index, "*"), []).append(row)
                grouped.setdefault((index, version), []).append(row)
        return grouped

    def _lookup(self, rows: Sequence[Event], index: int, version: str | None, *,
                by_day: bool = False) -> list[Event]:
        table = self._day_buckets.get(id(rows)) if by_day else None
        if table is None:
            table = self._buckets.get(id(rows), {})
        if version is None:
            return table.get((index, "*"), [])
        return table.get((index, version or ""), [])

    def _members_for(self, version: str | None) -> Mapping[tuple[Any, ...], list[Event]]:
        if version not in self._members:
            keys = list(self.num_spec.get("per") or [])
            grouped: dict[tuple[Any, ...], list[Event]] = {}
            for row in self.selected["num"]:
                if version is None or _version_ok(row, version):
                    grouped.setdefault(_key(row, keys), []).append(row)
            self._members[version] = grouped
        return self._members[version]

    def value(self, index: int, version: str | None, builtins: Mapping[str, Any] | None = None,
              thread_costs: Mapping[str, float | None] | None = None,
              days: tuple[date, date] | None = None) -> dict[str, Any]:
        """The same result ``evaluate`` returns for this period and version."""
        spec = self.spec
        formula = self.formula
        if self.day_attr is not None and days is None:
            return _not_tracked(f"level reads its period by the local dates of attribute {self.day_attr}, "
                                "which this read did not supply; ask for it with the viewer's timezone")
        builtins = builtins or {}
        start, end = self._windows[index]
        needed = [op['builtin'] for op in (self.num_spec, spec.get('den', {})) if 'builtin' in op]
        if formula == 'rate_per_run' and 'runs' in builtins:
            needed.append('runs')
        reason = next((builtins[name].reason for name in needed if builtins[name].reason), None)
        if reason:
            return _not_tracked(reason)

        bucket = partial(self._lookup, index=index, version=version,
                         by_day=self.day_attr is not None)
        raw_num = bucket(self.selected["num"])
        numerator = distinct(raw_num, self.num_spec.get("distinct"))
        # Coverage reads the period's rows before dedupe, exactly as evaluate's _coverage does.
        coverage = self._coverage(index, version, raw_num)
        num_builtin = builtins.get(self.num_spec.get('builtin'))
        n = num_builtin.n if num_builtin else len(numerator)
        unknown = num_builtin.unknown if num_builtin else 0
        runner: Callable[..., tuple[Any, ...]] = _FORMULAS[formula][0]
        if formula == "level":
            since: Any = days[0] if self.day_attr is not None and days is not None else start
            members = self._members_for(version)
            runner = partial(_level, day_attr=self.day_attr, since=since, version=version, members=members)
        outcome = runner(spec, numerator, self.selected, builtins, bucket, coverage, n, unknown,
                         thread_costs or {})
        value, n, unknown = outcome[0], outcome[1], outcome[2]
        label, label_mix = _labels(numerator)
        if num_builtin:
            label, label_mix = 'Observed', {'Observed': num_builtin.n}
        any_activity = self.activity.any(start, end, version)
        no_activity = formula == "count" and not num_builtin and not numerator and not any_activity
        too_few = n < spec["min_n"] or no_activity
        count = value if formula == "count" and not no_activity else None
        extra = {"as_of": outcome[3], "conflicted": outcome[4]} if formula == "level" else {}
        return {"value": None if too_few else value, "count": count, "n": n, "coverage": coverage,
                "label": label, "label_mix": label_mix, "unknown": unknown,
                "status": "too few" if too_few else "ok", "partial": bool(unknown), **extra}

    def _coverage(self, index: int, version: str | None,
                  numerator: Sequence[Event]) -> dict[str, int] | None:
        coverage = self.spec.get("coverage")
        if not coverage:
            return None
        key = coverage["by"]
        universe = self._lookup(self.selected["coverage_of"], index, version)
        labels = self._lookup(self.selected["coverage_labelled"], index, version) \
            if coverage.get("labelled") else numerator
        eligible = {attribute(row, key) for row in universe} - {None, ""}
        labelled = {attribute(row, key) for row in labels} - {None, ""}
        return {"n": len(eligible), "k": len(eligible & labelled)}
