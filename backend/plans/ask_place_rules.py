"""Where an ask sits in the person's Activity: Today or Later, worked out at read time.

Pure functions over one ``ask_places`` row (``plans.ask_place`` writes it) and the person's day.
Nothing here reads the database or the clock: the caller passes ``today`` (a date in the
person's stored zone) and the zone, so a frozen clock either side of midnight tests every rule.

The rules run in order and the first match wins (the Later pile's LP7):

1. The ask is not open at its source: not shown. The caller handles this, and passes no row for
   a row written for an earlier instance of a per-document ask.
2. The person put it in Today.
3. The person set it aside until a day: Later before that day, Today on it. Once the day has
   passed his day is spent: only a side written on or after the start of that day may move it.
4. The asker's date has arrived: Today, due or overdue; unless he set it aside with no day after
   that date had arrived and the asker has not re-dated it since.
5. The person set it aside with no day.
6. Its node sits in its own agent's Later.
7. The lead's side: a pull-up keeps it in Today; a Later counts while its lead is the scope's
   current, unpaused lead, the ask is unchanged since, and its day has not come.
8. The asker's date is ahead: Later until then.
9. Otherwise Today.

Every date is a calendar date (``YYYY-MM-DD``); every ``*_set_at`` is a UTC instant.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Mapping
from zoneinfo import ZoneInfo

TODAY = "today"
LATER = "later"


@dataclass(frozen=True)
class LeadView:
    """What the read resolved about the row's lead side; the store can't know it."""

    current: bool = False  # lead_id is the scope's current lead and its plan isn't paused
    marker_same: bool = False  # the ask hasn't changed since the version in lead_marker
    name: str | None = None  # the lead who placed it, whoever leads the scope now


@dataclass(frozen=True)
class AgentLater:
    """The ask's node sits in its own agent's Later (LP9)."""

    agent: str
    reason: str | None = None
    thread_id: str | None = None


@dataclass(frozen=True)
class Placement:
    """One ask's section and the reason the person sees for it."""

    place: str
    by: str | None = None  # person | lead | asker | agent | None (the default)
    reason: str | None = None
    date: str | None = None
    note: str | None = None  # the lead's or the agent's own words
    written_by: str | None = None  # the chat whose words ``note`` holds
    overdue_days: int | None = None  # asker's date only: 0 on the day, n once past
    name: str | None = None  # the lead's name, on a lead's placement

    def as_reason(self) -> dict[str, Any] | None:
        """The reason the read shows on the row, or None when nothing placed it."""
        if self.by is None and self.reason is None:
            return None
        out: dict[str, Any] = {"by": self.by, "reason": self.reason}
        if self.date:
            out["date"] = self.date
        if self.note:
            out["note"] = self.note
            out["written_by"] = self.written_by
        if self.name:
            out["name"] = self.name
        return out


def day_start(day: str, zone: ZoneInfo) -> datetime:
    """The UTC instant at which ``day`` begins in ``zone``."""
    local = datetime.combine(date.fromisoformat(day), time.min, tzinfo=zone)
    return local.astimezone(timezone.utc)


def _instant(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _on_or_after(value: str | None, floor: datetime) -> bool:
    instant = _instant(value)
    return instant is not None and instant >= floor


def _later_instant(a: str | None, b: str | None) -> bool:
    """True when instant ``a`` is strictly after ``b`` (both present)."""
    first, second = _instant(a), _instant(b)
    return first is not None and second is not None and first > second


def _absent_or_before(value: str | None, other: str | None) -> bool:
    """True when instant ``value`` is unset or strictly before ``other``."""
    first, second = _instant(value), _instant(other)
    return first is None or (second is not None and first < second)


def _overdue(due: str | None, today: date) -> int | None:
    if not due:
        return None
    days = (today - date.fromisoformat(due)).days
    return days if days >= 0 else None


@dataclass(frozen=True)
class _Sides:
    """The sides still in force after rules 2-3, with what rule 3's spent day removed."""

    person_later: bool
    person_set_at: str | None
    lead_place: str | None
    lead_counts: bool
    agent: AgentLater | None
    due: str | None
    future_due_counts: bool


def place_ask(
    row: Mapping[str, Any] | None,
    today: date,
    zone: ZoneInfo,
    *,
    lead: LeadView | None = None,
    agent: AgentLater | None = None,
) -> Placement:
    """Rules 2-9 for one ask. ``row`` is its ``ask_places`` row, or None when nobody placed it."""
    row = row or {}
    overdue = _overdue(row.get("asker_due"), today)
    early = _person_rules(row, today, overdue)
    if early is not None:
        return early
    lead = lead or LeadView()
    sides = _sides_in_force(row, today, zone, lead, agent)
    placed = (
        _asker_arrived(row, sides, today, zone, overdue)
        or _set_aside(sides, overdue)
        or _lead_rules(row, sides, today, overdue)
        or _asker_ahead(sides, today)
        or Placement(TODAY, overdue_days=overdue)
    )
    return replace(placed, name=lead.name) if placed.by == "lead" else placed


def _person_rules(row: Mapping[str, Any], today: date, overdue: int | None) -> Placement | None:
    """Rules 2 and 3 while his day is ahead or today."""
    person = row.get("person_place")
    if person == TODAY:
        return Placement(TODAY, "person", "today", overdue_days=overdue)
    until = row.get("person_until")
    if person != LATER or not until:
        return None
    day = date.fromisoformat(until)
    if day > today:
        return Placement(LATER, "person", "until", until, overdue_days=overdue)
    if day == today:
        return Placement(TODAY, "person", "back_today", until, overdue_days=overdue)
    return None


def _sides_in_force(
    row: Mapping[str, Any], today: date, zone: ZoneInfo, lead: LeadView, agent: AgentLater | None,
) -> _Sides:
    """Apply rule 3's spent day: older sides than the start of his day stop counting."""
    person = row.get("person_place")
    lead_place = row.get("lead_place")
    lead_later_counts = lead.current and lead.marker_same
    until = row.get("person_until")
    if person == LATER and until:  # his day has passed: rule 3, spent
        floor = day_start(until, zone)
        if lead_place == LATER and not _on_or_after(row.get("lead_set_at"), floor):
            lead_place = None
        return _Sides(
            person_later=False, person_set_at=None, lead_place=lead_place,
            lead_counts=lead_later_counts, agent=None, due=row.get("asker_due"),
            future_due_counts=_on_or_after(row.get("asker_set_at"), floor),
        )
    return _Sides(
        person_later=person == LATER, person_set_at=row.get("person_set_at"),
        lead_place=lead_place, lead_counts=lead_later_counts, agent=agent,
        due=row.get("asker_due"), future_due_counts=True,
    )


def _asker_arrived(
    row: Mapping[str, Any], sides: _Sides, today: date, zone: ZoneInfo, overdue: int | None,
) -> Placement | None:
    """Rule 4."""
    due = sides.due
    if overdue is None or not due:
        return None
    if sides.person_later and _on_or_after(sides.person_set_at, day_start(due, zone)) and \
            _absent_or_before(row.get("asker_set_at"), sides.person_set_at):
        return Placement(LATER, "person", "set_aside", overdue_days=overdue)
    return Placement(TODAY, "asker", "overdue" if overdue else "due", due, overdue_days=overdue)


def _set_aside(sides: _Sides, overdue: int | None) -> Placement | None:
    """Rules 5 and 6."""
    if sides.person_later:
        return Placement(LATER, "person", "set_aside", overdue_days=overdue)
    if sides.agent is not None:
        return Placement(LATER, "agent", "agent_later", note=_agent_note(sides.agent),
                         written_by=sides.agent.thread_id, overdue_days=overdue)
    return None


def _agent_note(agent: AgentLater) -> str:
    return f"{agent.agent}: {agent.reason}" if agent.reason else agent.agent


def _lead_rules(
    row: Mapping[str, Any], sides: _Sides, today: date, overdue: int | None,
) -> Placement | None:
    """Rule 7. A pull-up holds whatever the lead's standing; a Later only while it counts."""
    if sides.lead_place == TODAY:
        if _later_instant(row.get("asker_set_at"), row.get("lead_set_at")):
            return None  # the asker re-dated after the pull-up: rule 8 decides
        return Placement(TODAY, "lead", "pulled_up", note=row.get("lead_reason"),
                         written_by=row.get("lead_id"), overdue_days=overdue)
    if sides.lead_place != LATER or not sides.lead_counts:
        return None
    until = row.get("lead_until")
    if until and date.fromisoformat(until) <= today:
        return None  # its day has come: rules 8 and 9 decide
    if overdue is None and sides.due:
        # Its asker's day brings it back (rule 4), and holds it past the lead's while rule 8 counts it.
        until = sides.due if not until or sides.future_due_counts else min(until, sides.due)
    return Placement(LATER, "lead", "set_aside", until, note=row.get("lead_reason"),
                     written_by=row.get("lead_id"), overdue_days=overdue)


def _asker_ahead(sides: _Sides, today: date) -> Placement | None:
    """Rule 8."""
    if sides.due and sides.future_due_counts and date.fromisoformat(sides.due) > today:
        return Placement(LATER, "asker", "due", sides.due)
    return None


def next_change_day(rows: list[Mapping[str, Any]], today: date) -> date | None:
    """The first day after ``today`` on which any ask's section or overdue count can change."""
    candidates: list[date] = []
    for row in rows:
        for column in ("person_until", "lead_until", "asker_due"):
            value = row.get(column)
            if not value:
                continue
            day = date.fromisoformat(value)
            if day > today:
                candidates.append(day)
            elif column == "asker_due":
                candidates.append(today + timedelta(days=1))  # its overdue count moves on
            elif column == "person_until" and day == today:
                candidates.append(today + timedelta(days=1))  # his day becomes spent
    return min(candidates) if candidates else None


def later_ends(row: Mapping[str, Any], today: date, zone: ZoneInfo, lead: LeadView | None) -> str | None:
    """The day an ask in Later comes back by itself, by the rules; None when no stored day brings it."""
    days = {row.get(column) for column in ("lead_until", "asker_due")}
    for day in sorted(day for day in days if day and date.fromisoformat(day) > today):
        if place_ask(row, date.fromisoformat(day), zone, lead=lead).place == TODAY:
            return day
    return None


def lead_line(key: str, row: Mapping[str, Any] | None, today: date, zone: ZoneInfo, *,
              lead: LeadView | None, agent: AgentLater | None, cleared: bool = False) -> str:
    """The line a lead's ``place`` ends with: where the ask now is by the rules, not what was asked for."""
    row = row or {}
    placed = place_ask(row, today, zone, lead=lead, agent=agent)
    if cleared:
        section = "Today" if placed.place == TODAY else "Later"
        return f"Cleared: {key} follows its other sides again (now in {section})."
    if placed.place == TODAY:
        return f"Placed: {key} is in Today."
    if placed.by == "agent":
        return f"Placed: {key} stays in Later: its agent set this work aside."
    ends = later_ends(row, today, zone, lead)
    if ends is None:
        return f"Placed: {key} is in Later."
    whose = ", its asker's date" if ends == row.get("asker_due") and ends != row.get("lead_until") else ""
    return f"Placed: {key} is in Later until {ends}{whose}."


def raise_line(row: Mapping[str, Any] | None, today: date, zone: ZoneInfo, lead: LeadView | None = None) -> str:
    """The line a raise result ends with: where the ask now is and when that next changes.

    Chosen from the place the rules give after the asker's write, never from which side changed.
    """
    row = row or {}
    placed = place_ask(row, today, zone, lead=lead)
    if placed.by == "person":
        return _person_line(row, placed, today, zone, lead)
    if placed.place == TODAY:
        days = placed.overdue_days
        if days:
            unit = "day" if days == 1 else "days"
            return f"{placed.date} has passed, so it shows in Today as {days} {unit} overdue."
        return "The person sees it in Today."
    if placed.by == "asker":
        return f"It waits in the person's Later until {placed.date}, then moves to Today."
    if placed.by == "lead":
        ends = later_ends(row, today, zone, lead)
        return f"It waits in the person's Later{f' until {ends}' if ends else ''}: {placed.name} set it aside."
    return "It waits in the person's Later: its agent set this work aside."


def _person_line(
    row: Mapping[str, Any], placed: Placement, today: date, zone: ZoneInfo, lead: LeadView | None,
) -> str:
    due = row.get("asker_due")
    if placed.reason == "until":
        shown = ", and your date shows on it." if due else "."
        return f"The person put this in Later until {placed.date} themselves. It comes back to Today on that day{shown}"
    if placed.reason == "back_today":
        tomorrow = today + timedelta(days=1)
        after = place_ask(row, tomorrow, zone, lead=lead)
        if after.place == LATER and after.by == "asker":
            return ("The person asked to see this today, so it stays in their Today until tomorrow. "
                    f"From {tomorrow.isoformat()} it waits in their Later until {after.date}, then moves to Today.")
        return "The person asked to see this today, so it stays in their Today" + (
            "; your date shows on it." if due else ".")
    if placed.reason == "today":
        return "The person put this in Today themselves" + (
            "; your date is kept and shows on it." if due else ".")
    if due and date.fromisoformat(due) > today:
        return f"The person set this aside in their Later themselves. It comes back to Today on {due}, your date."
    return "The person set this aside in their Later themselves."
