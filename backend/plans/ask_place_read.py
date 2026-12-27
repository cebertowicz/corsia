"""Label each Activity task with Today or Later at read time. Reads only; never writes.

One select on ``ask_places`` by the person (primary-key prefix), one read of the stored zone, and
one select for asks whose node sits in its own agent's Later (LP9). The placement rules
(``plans.ask_place_rules``) run in memory. A row from an earlier instance of a per-document ask
counts as no row: the listed per-document keys that carry a row have their instance read in one
batch before the loop (``ask_place_sources.instances``). The lead side's standing is resolved only
for rows that carry one.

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
from typing import Any, Collection

from loguru import logger

from plans import ask_place, ask_place_rules as rules, user_ask
from plans.ask_place_sources import instances, probe, split_key

#: Orphan rows seen per kind, summed over full reads since the process started.
ORPHANS: Counter[str] = Counter()


def annotate(db, user_id: str, rows: list[dict], ranker: dict | None, *,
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
    agent_later = _agent_later(db, rows)
    current = instances(db, user_id, [row["key"] for row in rows if row["key"] in stored])
    lead_thread = ranker["thread_id"] if ranker else None
    in_force: list[dict[str, Any]] = []
    for row in rows:
        place_row = _current_row(row["key"], stored.get(row["key"]), current)
        if place_row is not None:
            in_force.append(place_row)
        placed = rules.place_ask(
            place_row, today, zone, lead=_lead_view(db, user_id, row["key"], place_row, lead_thread),
            agent=agent_later.get(row["key"]),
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


def _current_row(key: str, stored: dict | None, current: dict[str, str | None]) -> dict | None:
    """The stored row, or None when it was written for an earlier instance of a per-document ask.

    ``current`` holds each placed per-document key's instance, read in one batch before the loop.
    """
    if stored is None or split_key(key)[0] not in ask_place.PER_DOCUMENT:
        return stored
    return stored if stored.get("ask_instance") == current.get(key) else None


def _lead_view(db, user_id: str, key: str, place_row: dict | None, lead_thread: str | None) -> rules.LeadView | None:
    if not place_row or place_row.get("lead_place") != rules.LATER:
        return None
    from plans.pause_authority import thread_paused_since

    lead_id = place_row.get("lead_id")
    current = bool(lead_id) and lead_id == lead_thread and thread_paused_since(db, lead_id) is None
    marker = probe(db, user_id, key).marker if current else None
    return rules.LeadView(current=current, marker_same=marker is not None and marker == place_row.get("lead_marker"))


def _agent_later(db, rows: list[dict]) -> dict[str, rules.AgentLater]:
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
