"""Per-KPI evaluation accelerators for the agent-KPI read (#3210).

``KpiRead`` buckets one fitted KPI's selected facts once, so every period and workflow version
reads from those buckets instead of re-scanning the facts per call the way ``evaluate`` does.
``ActivityIndex`` answers the per-period activity check by lookup over sorted times. Each result
equals the ``evaluate`` call it replaces, on the same selected rows, because both finish in
``agent_kpi_formula.assemble``. Only tests call ``evaluate``, to check these reads against it.
"""
from __future__ import annotations

from bisect import bisect_left
from datetime import date, datetime
from functools import partial
from typing import Any, Mapping, Sequence

from core.agent_kpi_formula import assemble, day_attr_of, group_members, preflight
from core.agent_kpi_operands import Event, day_of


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
        self.day_attr = day_attr_of(spec)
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

    def counted_rows(self) -> list[Event]:
        """The numerator rows whose time falls in some period of this read."""
        table = self._buckets.get(id(self.selected["num"]), {})
        return [row for (_, rule), found in table.items() if rule == "*" for row in found]

    def _members_for(self, version: str | None) -> Mapping[tuple[Any, ...], list[Event]]:
        if version not in self._members:
            keys = list(self.num_spec.get("per") or [])
            self._members[version] = group_members(self.selected["num"], keys, version)
        return self._members[version]

    def value(self, index: int, version: str | None, builtins: Mapping[str, Any] | None = None,
              thread_costs: Mapping[str, float | None] | None = None,
              days: tuple[date, date] | None = None) -> dict[str, Any]:
        """The same result ``evaluate`` returns for this period and version.

        Both end in ``agent_kpi_formula.assemble``; this only finds the period's rows from the buckets.
        """
        builtins = builtins or {}
        refused = preflight(self.spec, builtins, days)
        if refused:
            return refused
        start, end = self._windows[index]
        return assemble(
            self.spec, self.selected, builtins, thread_costs or {}, days, start=start, version=version,
            bucket=partial(self._lookup, index=index, version=version, by_day=self.day_attr is not None),
            coverage_rows=partial(self._lookup, index=index, version=version),
            any_activity=lambda: self.activity.any(start, end, version),
            members=self._members_for(version) if self.formula == "level" else None)
