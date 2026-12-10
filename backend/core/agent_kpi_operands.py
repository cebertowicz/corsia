"""Selection and joins for declared KPI event operands."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from typing import Any, Mapping, Sequence

# The stored retraction marker (infra.outcome_events.TOMBSTONE) and the placeholder a level operand
# keeps in a retracted or unmatched key's place, so an unknown key never reads as an absent one.
RETRACTED = "retracted"
SUPPRESSED = "_suppressed"


@dataclass(frozen=True)
class Event:
    """One stored fact, with its source time, attributes and evidence."""
    name: str
    ts: datetime
    attrs: Mapping[str, Any]
    subject: str | None
    version: str | None
    label: str


def timestamp(value: str) -> datetime:
    """Parse a source timestamp into an ordered UTC instant."""
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (result if result.tzinfo else result.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def attribute(row: Event, key: str) -> Any:
    """Return a matchable attribute, including the reserved subject."""
    return row.subject if key == "subject" else row.attrs.get(key)


def day_of(row: Event, day_attr: str) -> date | None:
    """The local date a row's day attribute names, or None when it holds anything else."""
    value = attribute(row, day_attr)
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def matches_where(row: Event, where: Mapping[str, Any]) -> bool:
    """Apply declared equality and id presence predicates."""
    for key, expected in where.items():
        actual = attribute(row, key)
        if expected == "present":
            if actual is None or actual == "":
                return False
        elif expected == "absent":
            if actual is not None and actual != "":
                return False
        elif isinstance(expected, list):
            if actual not in expected:
                return False
        elif actual != expected:
            return False
    return True


def _one_per_key(rows: Sequence[Event], keys: Sequence[str], *, newest: bool,
                 order: str | None = None) -> list[Event]:
    """One row per key value, by ``order`` with source time breaking ties, or by source time alone.

    A row missing ``order`` ranks below every row that carries it, so a declared order never loses to
    a row that simply has no value for it.
    """
    selected: dict[tuple[Any, ...], Event] = {}
    if order is None:
        ordered = sorted(rows, key=lambda item: item.ts, reverse=newest)
    else:
        ordered = sorted(rows, key=lambda item: _ranked(item, order), reverse=True)
    for row in ordered:
        selected.setdefault(tuple(attribute(row, key) for key in keys), row)
    return list(selected.values())


def _ranked(row: Event, order: str) -> tuple[int, float, datetime]:
    """An orderable rank for ``order``: present values outrank absent ones, and ts breaks a tie."""
    value = attribute(row, order)
    known = isinstance(value, (int, float)) and not isinstance(value, bool)
    return (1 if known else 0, float(value) if known else 0.0, row.ts)


def _suppressed(row: Event) -> Event:
    """The placeholder a level operand keeps for a key whose top row was dropped (Amendment 1).

    It carries the row's name, source time and surviving attributes, so the formula can see the key was
    observed at this position without reading any value from it.
    """
    attrs = {key: value for key, value in row.attrs.items() if key != RETRACTED}
    attrs[SUPPRESSED] = True
    return replace(row, attrs=attrs)


def select(operand: Mapping[str, Any], facts: Sequence[Event], tombstones: Sequence[Event] = (),
           *, keep_suppressed: bool = False) -> list[Event]:
    """Select and optionally deduplicate an operand before applying joins.

    ``latest`` reads each item's current row, so ``where`` applies after it: a relabelled item leaves its
    old value. ``first`` reads the earliest row that qualifies, so ``where`` applies before it.

    ``tombstones`` are the retracted rows of the same events. They join the selection only under
    ``latest`` with ``order``, where a retracted row keeps its place; the row it picks is then dropped, so
    the key has no row. ``keep_suppressed`` (formula ``level`` only) keeps that dropped pick as a
    placeholder instead, so the key reads as unknown rather than as absent.
    """
    names = operand.get("event", [])
    names = [names] if isinstance(names, str) else names
    rows = [row for row in facts if row.name in names]
    where = operand.get("where", {})
    if "latest" in operand:
        order = operand.get("order")
        if order is not None:
            rows = [*rows, *(row for row in tombstones if row.name in names)]
        if order is None:
            rows = [row for row in _one_per_key(rows, operand["latest"], newest=True) if matches_where(row, where)]
        else:
            kept: list[Event] = []
            for row in _one_per_key(rows, operand["latest"], newest=True, order=order):
                holder = _keep_or_suppress(row, where, keep_suppressed)
                if holder is not None:
                    kept.append(holder)
            rows = kept
    else:
        rows = [row for row in rows if matches_where(row, where)]
        if "first" in operand:
            rows = _one_per_key(rows, operand["first"], newest=False)
    clauses = operand.get("match", [])
    indexes = []
    for clause in clauses:
        index: dict[Any, list[Event]] = {}
        for fact in facts:
            if fact.name == clause["event"] and matches_where(fact, clause.get("where", {})):
                index.setdefault(attribute(fact, clause["on"]), []).append(fact)
        indexes.append(index)
    return [matched for row in rows if (matched := _join(row, clauses, indexes)) is not None]


def _keep_or_suppress(row: Event, where: Mapping[str, Any], keep_suppressed: bool) -> Event | None:
    """The picked row to keep: itself when it qualifies, a placeholder under level, else nothing."""
    if not row.attrs.get(RETRACTED) and matches_where(row, where):
        return row
    return _suppressed(row) if keep_suppressed else None


def _join(row: Event, clauses: Sequence[Mapping[str, Any]],
          indexes: Sequence[Mapping[Any, list[Event]]]) -> Event | None:
    for clause, index in zip(clauses, indexes):
        value = attribute(row, clause["on"])
        matches = index.get(value, []) if value is not None else []
        count = len(matches)
        mode = clause["mode"]
        if (mode == "exists" and not count) or (mode == "absent" and count) or (mode == "exactly_one" and count != 1):
            return None
        if clause.get("anchor") and matches:
            anchor = max(matches, key=lambda fact: fact.ts)
            row = replace(row, ts=anchor.ts, version=anchor.version)
    return row


def distinct(rows: Sequence[Event], key: str | None) -> list[Event]:
    """Keep one row per distinct attribute, or per source day."""
    if not key:
        return list(rows)
    chosen: dict[Any, Event] = {}
    for row in rows:
        value = row.ts.date() if key == "day" else attribute(row, key)
        chosen.setdefault(value, row)
    return list(chosen.values())
