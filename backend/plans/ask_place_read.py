"""Label each Activity task with Today or Later at read time. Reads only; never writes.

One select on ``ask_places`` by the person (primary-key prefix), one read of the stored zone, and
one select for asks whose node sits in its own agent's Later (LP9). The placement rules
(``plans.ask_place_rules``) run in memory. A row from an earlier instance of a per-document ask
counts as no row. The listed keys that carry a row on a document, or a lead's Later, have their
sources read in one batch before the loop (``ask_place_sources.read_asks``). A lead side's standing
is worked out against the lead of the ask's own project, looked up once per project
(``ask_place_lead``), so an ask sits in the same section in its project's list and the workspace's.

The list keeps its order inside each section; Today comes first, then Later with dated asks by
date. Places come in the same read as the list, so a failure here fails the read (no flat list).

Orphans: on a full unscoped read only (every kind listed, no project filter), a stored row whose
key is in neither the task list nor Notifications is an orphan: its ask left without its source
calling ``end()``, or its key changed at source. They're counted per kind in ``ORPHANS`` (process
memory, since start) and in one log line per read that finds any. Nothing is removed here: the
nightly retention run removes rows that stayed orphans for 30 days (``plans.ask_place_retention``).
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Collection, Mapping

from loguru import logger

from plans import ask_place, ask_place_rules as rules, user_ask
from plans.ask_place_lead import Leads
from plans.ask_place_sources import SourceAsk, read_asks, split_key

#: Orphan rows seen per kind, summed over full reads since the process started.
ORPHANS: Counter[str] = Counter()


def annotate(db, user_id: str, rows: list[dict], *,
             now: datetime | None = None, every_key: Collection[str] | None = None) -> dict[str, Any]:
    """Add ``place``, ``place_reason`` and ``overdue_days`` to each row, reorder by section, and
    return the list-level fields: counts, ``next_change_at``, ``server_now`` and ``time_zone``.

    ``every_key``: given only on a full unscoped read, every key listed (tasks and Notifications);
    stored rows outside it are counted as orphans."""
    now = now or datetime.now(timezone.utc)
    today, zone, zone_name = ask_place.person_today(db, user_id, now)
    stored = {str(r["ask_key"]): dict(r) for r in db.execute("SELECT * FROM ask_places WHERE user_id=?", (user_id,))}
    if every_key is not None:
        count_orphans(stored, every_key)
    set_aside = agent_later(db, rows)
    current = read_asks(db, user_id, [row["key"] for row in rows if _needs_source(row["key"], stored)])
    leads = Leads(db, user_id)
    in_force: list[dict[str, Any]] = []
    for row in rows:
        place_row = _current_row(row["key"], stored.get(row["key"]), current)
        if place_row is not None:
            in_force.append(place_row)
        project_id = (row.get("source") or {}).get("project_id")
        placed = rules.place_ask(
            place_row, today, zone, lead=leads.view(place_row, current.get(row["key"]), project_id),
            agent=set_aside.get(row["key"]),
        )
        row["place"] = placed.place
        row["place_reason"] = placed.as_reason()
        row["overdue_days"] = placed.overdue_days
    rows.sort(key=_section_order)
    later = sum(row["place"] == rules.LATER for row in rows)
    change = rules.next_change_day(in_force, today)
    return {
        "today_count": len(rows) - later, "later_count": later,
        "next_change_at": rules.day_start(change.isoformat(), zone).isoformat() if change else None,
        "server_now": now.isoformat(), "time_zone": zone_name,
    }


def without_set_aside(db, user_id: str, rows: list[dict]) -> list[dict]:
    """The rows in the order given, each with its place, less those now in Later because their agent set them aside."""
    annotate(db, user_id, list(rows))  # a copy: it reorders the list it is given
    return [row for row in rows if (row["place_reason"] or {}).get("by") != "agent"]


def asker_dates(db, user_id: str, asks: Mapping[str, SourceAsk]) -> dict[str, str]:
    """The day each ask's own asker gave it, whatever places it now; ``asks`` is what ``read_asks`` returned."""
    dated = {str(row["ask_key"]): dict(row) for row in db.execute(
        "SELECT ask_key, ask_instance, asker_due FROM ask_places WHERE user_id=? AND asker_due IS NOT NULL",
        (user_id,))}
    return {key: str(row["asker_due"]) for key in asks if (row := _current_row(key, dated.get(key), asks))}


def lead_line(db, user_id: str, listed: dict, row: Mapping[str, Any], ask: SourceAsk, *, cleared: bool) -> str:
    """What a lead's ``place`` answers: where the ask now is, by the rules every list read uses.

    ``listed`` is the ask's row on the Activity list, ``row`` its stored sides.
    """
    key = listed["key"]
    today, zone, _ = ask_place.person_today(db, user_id)
    lead = Leads(db, user_id).of_ask(row, ask)
    return rules.lead_line(key, row, today, zone, lead=lead, agent=agent_later(db, [listed]).get(key), cleared=cleared)


def waits_for_its_agent(db, user_id: str, listed: dict, row: Mapping[str, Any], ask: SourceAsk) -> bool:
    """Whether the ask is in Later because its own agent set the work aside, whatever its lead says."""
    today, zone, _ = ask_place.person_today(db, user_id)
    agent = agent_later(db, [listed]).get(listed["key"])
    return rules.place_ask(row, today, zone, lead=Leads(db, user_id).of_ask(row, ask), agent=agent).by == "agent"


def count_orphans(stored: Collection[str], every_key: Collection[str]) -> dict[str, int]:
    """Count, per kind, the stored keys a full read didn't list; log them when there are any."""
    listed = set(every_key)
    found = Counter(split_key(key)[0] for key in stored if key not in listed)
    if found:
        ORPHANS.update(found)
        logger.info("ask places: orphan rows on a full read kinds={} total_since_start={}", dict(found), dict(ORPHANS))
    return dict(found)


def _section_order(row: dict) -> tuple:
    if row["place"] == rules.TODAY:
        return (0, "")
    # Later: every dated row (an asker's due day, the person's day, a lead's day) by its date, then the rest.
    reason = row["place_reason"] or {}
    return (1, reason.get("date") or "9999-99-99")


def _needs_source(key: str, stored: Mapping[str, dict]) -> bool:
    """Whether the ask's own source decides if its row still counts: its instance, or a lead's version."""
    row = stored.get(key)
    return row is not None and (split_key(key)[0] in ask_place.PER_DOCUMENT or row["lead_place"] == rules.LATER)


def _current_row(key: str, stored: dict | None, current: Mapping[str, SourceAsk]) -> dict | None:
    """The stored row, or None when it was written for an earlier instance of a per-document ask."""
    if stored is None or split_key(key)[0] not in ask_place.PER_DOCUMENT:
        return stored
    return stored if stored.get("ask_instance") == current[key].instance else None


def agent_later(db, rows: list[dict]) -> dict[str, rules.AgentLater]:
    """Asks whose node sits in its own agent's Later: a task's or decision's node, or the node
    whose open review request is on a review's or draft's document (one per document)."""
    by_node: dict[str, str] = {}
    by_document: dict[str, str] = {}
    for row in rows:
        detail = row.get("detail") or {}
        if row["kind"] in ("task", "decision") and detail.get("node_id"):
            by_node[str(detail["node_id"])] = row["key"]
        elif row["kind"] in ("review", "draft") and detail.get("artifact_id"):
            by_document[str(detail["artifact_id"])] = row["key"]
    owner = "LEFT JOIN threads t ON t.id=p.owner_id AND p.owner_kind='thread'"
    out: dict[str, rules.AgentLater] = {}
    for keys, sql in (
        (by_node, "SELECT n.id, t.id AS thread_id, t.title AS agent FROM plan_nodes n JOIN plans p ON p.id=n.plan_id"
                  f" {owner} WHERE n.later=1 AND n.id IN (SELECT value FROM json_each(?))"),
        (by_document, user_ask.open_asks_sql("l.artifact_id AS id, t.id AS thread_id, t.title AS agent", joins=owner, by="all")
                      + " AND n.later=1 AND l.artifact_id IN (SELECT value FROM json_each(?))"),
    ):
        if not keys:
            continue
        for hit in db.execute(sql, (json.dumps(list(keys)),)).fetchall():
            out[keys[str(hit["id"])]] = rules.AgentLater(
                agent=str(hit["agent"] or "its agent"), thread_id=hit["thread_id"])
    return out
