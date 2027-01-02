"""The sorted points in groups, and the rows behind one group.

Both read the same rows and place each one once (``_Placed``), so a group's count is always the number of
rows it opens. Local only is judged before anything is counted or a page is cut: a private point is
counted as Local only and under its agent, and never in a cause or an ending, which would say what its row withholds.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any, Literal, get_args

from core.correction_points import agent_names, correction_counts, ending_key, list_items, list_sql, point_endings
from core.correction_points_private import LocalOnly
from core.measurement_scope import Grain, MeasurementScope, local_today, parse_zone
from infra.time import utc_storage_datetime

Breakdown = Literal["cause", "ended", "agent"]
MISSED, DETAIL, LOCAL = "missed", "detail", "local"
# A miss with no cause recorded, or a point with no closing answer.
NONE = "none"
# Every value the asker did not name, whatever is stored.
OTHER = "other"
# The one entry for chats whose every row withholds their name.
LOCAL_CHATS = "local_chats"
_MISSED_TIERS = ("miss", "serious")
# The parts a group can name, beside a stored value.
_PARTS = {
    ("cause", "miss"): MISSED, ("cause", "detail"): DETAIL, ("cause", "local"): LOCAL, ("ended", "local"): LOCAL,
}
_RECENT_DAYS = {"days": 7, "weeks": 28}


@dataclass(frozen=True)
class _Placed:
    """One sorted point, its part, and its key in each breakdown; None where it is in no group of it."""

    row: sqlite3.Row
    part: str
    cause: str | None
    ended: str | None
    agent: str


def _sorted_points(
    db: sqlite3.Connection, user_id: str, scope: MeasurementScope, private: LocalOnly,
) -> tuple[list[_Placed], dict[str, tuple[str, bool]]]:
    """Every sorted point placed, newest first, and the name of each agent they reached."""
    params = {**scope.params(user_id), "bucket": "sorted", "limit": -1, "offset": 0}
    rows = db.execute(list_sql("l.bucket=:bucket"), params).fetchall()
    endings = point_endings(db, rows)
    agents = agent_names(db, rows)
    private.judge(row["agent_id"] for row in rows)
    hidden = [private.correction(row["agent_id"], row["path"]) for row in rows]
    named = {row["agent_id"] for row, is_hidden in zip(rows, hidden, strict=True)
             if not is_hidden or agents[row["agent_id"]][1]}
    placed = []
    for row, is_hidden in zip(rows, hidden, strict=True):
        agent = row["agent_id"] if row["agent_id"] in named else LOCAL_CHATS
        if is_hidden:
            placed.append(_Placed(row, LOCAL, None, None, agent))
            continue
        said = json.loads(row["attributes"])
        missed = said["tier"] in _MISSED_TIERS
        placed.append(_Placed(
            row, MISSED if missed else DETAIL, (said.get("cause") or NONE) if missed else None,
            endings.get(ending_key(row), {}).get("outcome") or NONE, agent,
        ))
    return placed, agents


def correction_overview(
    db: sqlite3.Connection, user_id: str, scope: MeasurementScope, grain: Grain,
) -> dict[str, Any]:
    """The counts, and the sorted points by cause, by how they ended and by agent."""
    counts = correction_counts(db, user_id, scope)
    points, agents = _sorted_points(db, user_id, scope, LocalOnly(db))
    recent_from = _recent_from(counts["since"], grain)
    recent = None if recent_from is None else [
        point for point in points if utc_storage_datetime(point.row["made_at"]) >= recent_from]

    def tallies(breakdown: Breakdown) -> list[dict[str, Any]]:
        lately = None if recent is None else _count(recent, breakdown)
        return [
            {"key": key, **({"name": agents[key][0] if key in agents else None} if breakdown == "agent" else {}),
             "count": count, **({} if lately is None else {"recent": lately[key]})}
            for key, count in _count(points, breakdown).items()
        ]

    parts = _count(points, "part")
    lately = {} if recent is None else {f"{part}_recent": _count(recent, "part")[part] for part in (MISSED, DETAIL, LOCAL)}
    return {**counts, "groups": {
        **{part: parts[part] for part in (MISSED, DETAIL, LOCAL)}, **lately,
        **{breakdown: tallies(breakdown) for breakdown in get_args(Breakdown)},
    }}


def _count(points: list[_Placed], place: Breakdown | Literal["part"]) -> Counter[str]:
    return Counter(key for point in points if (key := getattr(point, place)) is not None)


def _recent_from(since: str | None, grain: Grain) -> datetime | None:
    """When the latest 7 or 28 of the viewer's days began; None while ``since`` is one of them, when every point is recent."""
    zone = parse_zone(grain.zone)
    days = _RECENT_DAYS[grain.kind]
    first = local_today(zone) - timedelta(days=days - 1)
    if since is None or utc_storage_datetime(since).astimezone(zone).date() >= first:
        return None
    return datetime.combine(first, time.min, zone)


def group_list(
    db: sqlite3.Connection, user_id: str, scope: MeasurementScope, breakdown: Breakdown, group: str, known: frozenset[str],
    *, limit: int, offset: int, private: LocalOnly,
) -> dict[str, Any]:
    """One page of the points counted under one group, as the sorted list shows them."""
    points, _agents = _sorted_points(db, user_id, scope, private)
    part = _PARTS.get((breakdown, group))

    def held(point: _Placed) -> bool:
        if part is not None:
            return point.part == part
        key = getattr(point, breakdown)
        return key is not None and (key not in known if group == OTHER and breakdown != "agent" else key == group)

    found = [point.row for point in points if held(point)]
    return {
        "items": list_items(db, found[offset:offset + limit], private),
        "next_offset": offset + limit if len(found) > offset + limit else None,
    }
