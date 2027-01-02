"""The one writer of ``ask_places``: where each of the person's asks sits in Activity.

Three writers share this module, each running in the caller's transaction and never committing:

- the person (``person_move`` and ``person_restore``, his Undo), from his own session;
- the asker (``asker_due``), from a raise tool's optional ``due``/``clear_due``;
- the lead (``lead_move``), from ``attention_rank``'s ``place``, which checks who may place what.

A person's or asker's write also drops a lead's Later that no longer counts (its lead was replaced
or paused, or the ask changed), so it can't come back if that lead does. Every write clears ``orphan_since``, the nightly retention run's mark (``plans.ask_place_retention``).

``end`` is called by each source's settle path: it records ``activity.ask.left`` with the row's sides
as stored (none for a per-document row written for an earlier instance) and deletes the row. Every
side write records ``activity.ask.placed``. After the caller commits, ``notify`` tells the person's
open pages to re-read Activity.

A per-document ask (``review:``, ``doc:``) holds while its document keeps anything open: a partial
read or one review answered among several is not an exit. Its source names the instance by the
oldest open item, so when that item goes and others stay, the settle path calls ``carry`` and the
row moves to the new oldest (``activity.ask.placed``, writer ``platform``, sides unchanged), so
every event of one placement chains on the instance its neighbour carries.

The store owns only the place, never the ask: whether it is open, and its text, stay with its
source (``plans.ask_place_sources``). Today or Later is worked out at read time
(``plans.ask_place_rules``); nothing here fires at a date.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date, datetime, timezone
from typing import Any, Collection, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from plans import ask_place_events as events
from plans import ask_place_rules as rules
from plans.ask_place_events import NO_SOURCE, Source
from plans.ask_place_lead import Leads, spent
from plans.ask_place_sources import SourceAsk, probe, split_key
from plans.errors import PlanInputError, PlanRefusal

PERSON_SIDE = ("person_place", "person_until", "person_set_at")
ASKER_SIDE = ("asker_due", "asker_id", "asker_set_at")
LEAD_SIDE = ("lead_place", "lead_until", "lead_reason", "lead_id", "lead_marker", "lead_set_at")
_ALL = PERSON_SIDE + LEAD_SIDE + ASKER_SIDE
PER_DOCUMENT = ("review", "doc")

NO_LONGER_WAITING = "This is no longer waiting on you."


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def valid_date(value: Any, field: str) -> str:
    """A calendar date ``YYYY-MM-DD``; refuses anything else with the field's name."""
    if isinstance(value, str) and len(value) == 10:
        try:
            date.fromisoformat(value)
            return value
        except ValueError:
            pass
    raise PlanInputError(f"`{field}` must be a calendar day written YYYY-MM-DD, for example 2026-12-21.")


def stored_zone(db, user_id: str) -> str:
    """The person's stored zone; before one is stored, the machine's, else UTC. Never writes."""
    row = db.execute("SELECT time_zone FROM person_settings WHERE user_id=?", (user_id,)).fetchone()
    if row is not None:
        return str(row["time_zone"])
    from infra.user_profile import mac_timezone

    return mac_timezone() or "UTC"


def zone_info(name: str) -> ZoneInfo:
    """The stored zone; UTC (logged) if this machine's zone database no longer knows it."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        logging.getLogger(__name__).warning("ask places: unknown stored time zone %r; reading the day in UTC", name)
        return ZoneInfo("UTC")


def person_today(db, user_id: str, now: datetime | None = None) -> tuple[date, ZoneInfo, str]:
    """The person's calendar day now, with their zone and its stored name."""
    name = stored_zone(db, user_id)
    zone = zone_info(name)
    return (now or datetime.now(timezone.utc)).astimezone(zone).date(), zone, name


def _row(db, user_id: str, ask_key: str) -> dict[str, Any] | None:
    row = db.execute("SELECT * FROM ask_places WHERE user_id=? AND ask_key=?", (user_id, ask_key)).fetchone()
    return dict(row) if row is not None else None


def sides(db, user_id: str, ask_key: str, instance: str | None) -> dict[str, Any]:
    """The stored row, or an empty one when none exists or it was written for an earlier instance."""
    row = _row(db, user_id, ask_key)
    if row is None or (split_key(ask_key)[0] in PER_DOCUMENT and row.get("ask_instance") != instance):
        return {"user_id": user_id, "ask_key": ask_key, **{column: None for column in _ALL}}
    return row


def _save(db, row: dict[str, Any], instance: str | None) -> dict[str, Any] | None:
    """Upsert the row, or delete it once no side is left."""
    row = {**row, "ask_instance": instance, "orphan_since": None}
    if all(row[column] is None for column in ("person_place", "lead_place", "asker_due")):
        db.execute("DELETE FROM ask_places WHERE user_id=? AND ask_key=?", (row["user_id"], row["ask_key"]))
        return None
    columns = ("user_id", "ask_key", *_ALL, "ask_instance", "orphan_since")
    updates = ",".join(f"{column}=excluded.{column}" for column in columns[2:])
    db.execute(
        f"INSERT INTO ask_places ({','.join(columns)}) VALUES ({','.join('?' * len(columns))})"
        f" ON CONFLICT(user_id, ask_key) DO UPDATE SET {updates}",
        tuple(row[column] for column in columns),
    )
    return row


def _open(db, user_id: str, ask_key: str):
    ask = probe(db, user_id, ask_key)
    if not ask.open:
        raise PlanRefusal(NO_LONGER_WAITING)
    return ask


def person_move(db, user_id: str, ask_key: str, place: str | None, until: str | None = None,
                *, at: str | None = None) -> dict[str, Any]:
    """Set the person's side: ``later`` (with an optional day), ``today``, or None (unset).

    Returns the side it replaced, set time included, so ``person_restore`` can put it back exactly.
    """
    if place not in ("later", "today", None):
        raise PlanInputError("place must be 'later', 'today' or null")
    if until is not None:
        if place != "later":
            raise PlanInputError("a day goes only with place 'later'")
        until = valid_date(until, "until")
    ask = _open(db, user_id, ask_key)
    row = sides(db, user_id, ask_key, ask.instance)
    replaced = {column: row[column] for column in PERSON_SIDE}
    at = at or _now()
    row.update(person_place=place, person_until=until, person_set_at=at if place else None)
    _drop_spent_lead(db, user_id, row, ask)
    _write(db, row, ask.instance, user_id, ask_key, "person", at)
    return replaced


def _valid_set_at(value: Any, place: str | None) -> None:
    """A restored ``person_set_at``: an ISO 8601 time no later than now, present whenever a place is."""
    if value is None:
        if place is not None:
            raise PlanInputError("`person_set_at` is required when `person_place` is set.")
        return
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else None
    except ValueError:
        instant = None
    if instant is None:
        raise PlanInputError("`person_set_at` must be a time written in ISO 8601, for example 2026-12-18T21:00:00+00:00.")
    if (instant if instant.tzinfo else instant.replace(tzinfo=timezone.utc)) > datetime.now(timezone.utc):
        raise PlanInputError("`person_set_at` can't be later than now.")


def person_move_document(db, plan_id: str, artifact_id: str, place: str | None,
                         condition: Mapping[str, Any] | None) -> None:
    """The ``clear``/``defer`` path on a document's ask: his Later (a deadline gives its day) or a clear."""
    user_id = person_for_plan(db, plan_id)
    if user_id is None:
        raise PlanRefusal("This ask's plan names no person, so it can't be placed in anyone's Activity.")
    until = None
    if place == "later" and condition and condition.get("type") == "deadline":
        _, zone, _ = person_today(db, user_id)
        until = datetime.fromisoformat(str(condition["value"])).astimezone(zone).date().isoformat()
    person_move(db, user_id, f"review:{artifact_id}", place, until)


def person_restore(db, user_id: str, ask_key: str, side: Mapping[str, Any], *, at: str | None = None) -> None:
    """The person's Undo: write back exactly the side a move replaced, set time included.

    The side comes back from the client, and every Activity read parses it, so each field is
    checked here before it is stored.
    """
    restored = {column: side.get(column) for column in PERSON_SIDE}
    if restored["person_place"] not in ("later", "today", None):
        raise PlanInputError("person_place must be 'later', 'today' or null")
    if restored["person_until"] is not None:
        if restored["person_place"] != "later":
            raise PlanInputError("person_until goes only with person_place 'later'")
        valid_date(restored["person_until"], "person_until")
    _valid_set_at(restored["person_set_at"], restored["person_place"])
    ask = _open(db, user_id, ask_key)
    row = sides(db, user_id, ask_key, ask.instance)
    row.update(restored)
    _drop_spent_lead(db, user_id, row, ask)
    _write(db, row, ask.instance, user_id, ask_key, "person", at or _now())


def asker_due(db, user_id: str, ask_key: str, *, due: str | None, clear_due: bool, asker_id: str | None,
              at: str | None = None, source: Source = NO_SOURCE, reader: str | None = None) -> str:
    """Apply a raise tool's ``due``: a new day replaces, ``clear_due`` clears, neither keeps.

    A new day is one that differs from the stored one: repeating it writes nothing, so it can't
    outrank a later set-aside by the person (rules 3 and 4 compare ``asker_set_at``). Never touches
    the person's side. Returns the raise result's placement line, worked out by the placement rules
    after the write, as ``reader``, the chat that gets it, may read it.
    """
    if due is not None and clear_due:
        raise PlanInputError("Pass either `due` or `clear_due`, not both.")
    if due is not None:
        due = valid_date(due, "due")
    ask = probe(db, user_id, ask_key)
    row = sides(db, user_id, ask_key, ask.instance)
    if (due is not None and due != row["asker_due"]) or (clear_due and row["asker_due"] is not None):
        at = at or _now()
        row.update(asker_due=due, asker_id=asker_id, asker_set_at=at)
        _drop_spent_lead(db, user_id, row, ask)
        _write(db, row, ask.instance, user_id, ask_key, "asker", at, source)
    return _raise_line(db, user_id, sides(db, user_id, ask_key, ask.instance), ask, reader)


def preview_due(db, user_id: str, ask_key: str, *, due: str | None, clear_due: bool,
                reader: str | None = None) -> str:
    """The line ``asker_due`` would give once the ask is raised, with nothing written."""
    ask = probe(db, user_id, ask_key)
    row = sides(db, user_id, ask_key, ask.instance)
    if due is not None:
        row = {**row, "asker_due": valid_date(due, "due"), "asker_set_at": _now()}
    elif clear_due:
        row = {**row, "asker_due": None}
    return _raise_line(db, user_id, row, ask, reader)


def _raise_line(db, user_id: str, row: dict[str, Any], ask: SourceAsk, reader: str | None) -> str:
    from plans.withheld_projection import Withheld  # it loads the boundary, which loads this module

    today, zone, _ = person_today(db, user_id)
    lead = Leads(db, user_id).of_ask(row, ask)
    if lead is not None and (words := Withheld(reader, db=db).owner("thread", row["lead_id"])):
        lead = replace(lead, name=words)
    return rules.raise_line(row, today, zone, lead)


def _drop_spent_lead(db, user_id: str, row: dict[str, Any], ask: SourceAsk) -> None:
    """Clear a lead's Later that no longer counts from a row about to be written."""
    if spent(row, Leads(db, user_id).of_ask(row, ask)):
        row.update(dict.fromkeys(LEAD_SIDE))


def lead_move(db, row: dict[str, Any], ask: SourceAsk, place: str | None, *, lead_id: str,
              until: str | None = None, reason: str | None = None, source: Source = NO_SOURCE) -> dict[str, Any]:
    """Set the lead's side (``later``, ``today``) or clear it (None); return the row's sides after it.

    ``row`` is what ``sides`` read in this transaction, after which the caller checked that the lead
    may move the ask. ``ask`` is the version the lead read: it is stored, so an ask that changes
    after that read is back in Today. Never touches another side or the list's order.
    """
    at = _now()
    row = {**row, **dict.fromkeys(LEAD_SIDE)}
    if place is not None:
        row.update(lead_place=place, lead_until=until, lead_reason=reason, lead_id=lead_id,
                   lead_marker=ask.version, lead_set_at=at)
    _write(db, row, ask.instance, row["user_id"], row["ask_key"], "lead", at, source)
    return row


def _write(db, row: dict[str, Any], instance: str | None, user_id: str, ask_key: str, writer: str, at: str,
           source: Source = NO_SOURCE) -> None:
    saved = _save(db, row, instance)
    events.record_placed(db, user_id=user_id, ask_key=ask_key, kind=split_key(ask_key)[0], writer=writer,
                         at=at, row=saved, instance=instance, time_zone=stored_zone(db, user_id), source=source)


def _rows(db, ask_key: str, user_id: str | None) -> list:
    """The key's stored rows; a ``doc:`` ask is the one person's own (unread is per person)."""
    if user_id and split_key(ask_key)[0] == "doc":
        return db.execute("SELECT * FROM ask_places WHERE ask_key=? AND user_id=?", (ask_key, user_id)).fetchall()
    return db.execute("SELECT * FROM ask_places WHERE ask_key=?", (ask_key,)).fetchall()


def carry(db, ask_key: str, *, run: Collection[str], instance: str, user_id: str | None = None,
          source: Source = NO_SOURCE) -> None:
    """A per-document ask stays open on ``instance``: a row written for any id in ``run`` moves to it.

    ``run`` is the items that were open a moment ago and are gone now while others stay, so a row
    on one of them belongs to this same stretch of the ask. Runs in the settle path's transaction.
    """
    for row in _rows(db, ask_key, user_id):
        if row["ask_instance"] in run and row["ask_instance"] != instance:
            _write(db, dict(row), instance, str(row["user_id"]), ask_key, "platform", _now(), source)


def end(db, ask_key: str, *, how: str, by: str, raised_at: str | None = None,
        agent_later: bool | None = None, left_at: str | None = None, instance: str | None = None,
        run: Collection[str] = (), user_id: str | None = None, time_zone: str | None = None,
        source: Source = NO_SOURCE) -> None:
    """The ask left Activity: record one exit per stored row (or one with no sides), delete them.

    A per-document ask passes the ``instance`` that is leaving and may pass the ``run`` of items it
    held a moment ago: a row written for any of them exits with its sides on its own instance (a
    concurrent read may have carried it); a row written for an earlier stretch exits with no sides,
    as the read showed it (``sides``). ``user_id`` names the person for an exit with no row, and
    ``time_zone`` spares a zone read per exit when the caller ends many. Runs in the settle path's
    own transaction; no placement rule runs here.
    """
    left_at = left_at or _now()
    kind = split_key(ask_key)[0]
    per_document = kind in PER_DOCUMENT
    leaving = instance if per_document else None
    cause = {"how": how, "by": by, "raised_at": raised_at,
             "agent_later": None if agent_later is None else ("true" if agent_later else "false")}
    rows = _rows(db, ask_key, user_id)
    if not rows:
        zone = time_zone or (stored_zone(db, user_id) if user_id else None)
        events.record_left(db, user_id=user_id, ask_key=ask_key, kind=kind, left_at=left_at, row=None,
                           cause=cause, instance=leaving, source=source, time_zone=zone)
        return
    for row in rows:
        stored = row["ask_instance"]
        current = not per_document or stored == leaving or stored in run
        person = str(row["user_id"])
        zone = time_zone if time_zone and person == user_id else stored_zone(db, person)
        events.record_left(db, user_id=person, ask_key=ask_key, kind=kind, left_at=left_at,
                           row=row if current else None, cause=cause, source=source, time_zone=zone,
                           instance=stored if per_document and current else leaving)
        db.execute("DELETE FROM ask_places WHERE ask_key=? AND user_id=?", (ask_key, person))


def notify(user_id: str | None, scope: str | None = None) -> None:
    """After commit: the person's open Activity re-reads. Best effort, as every page push is."""
    from infra import state

    if user_id:
        state.broadcast_to_user(user_id, {"type": "activity_places_changed", "scope": scope})


def person_for_plan(db, plan_id: str) -> str | None:
    """The person an ask on this plan waits on: its owner thread's person, else the only person."""
    row = db.execute(
        "SELECT t.user_id FROM plans p JOIN threads t ON t.id=p.owner_id AND p.owner_kind='thread'"
        " WHERE p.id=?", (plan_id,),
    ).fetchone()
    if row is not None and row["user_id"]:
        return str(row["user_id"])
    return only_person(db)


def only_person(db) -> str | None:
    """The install's one person, or None when there are none or several."""
    users = db.execute("SELECT id FROM users LIMIT 2").fetchall()
    return str(users[0]["id"]) if len(users) == 1 else None
