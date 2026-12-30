"""Corrections beside accepted outcomes, period by period, and the rows behind one period.

The trend starts on the day this install first asked any agent to sort a correction, whatever project or
agent is chosen, so weeks without a correction are drawn. That day is read from the journal, which deleting a chat or a
document leaves alone.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from api.measurement_queries import outcome_ctes
from api.measurement_scope import query_params, scope_cte
from core.correction_points import FIRST_ASKED_SQL, LISTED, list_items, list_sql
from core.correction_points_private import LocalOnly
from core.corrections_recording import CORRECTION_EVENT, version_key_sql
from core.measurement_scope import Grain, MeasurementScope, local_midnights, local_today, parse_zone
from infra.time import utc_storage_datetime

# Stored timestamps come in ``T`` and space forms; to the minute, which every local midnight falls on.
_MINUTE = "replace(substr({},1,16),'T',' ')"
_MADE_AT = _MINUTE.format("l.made_at")
# A new classifier version judges what arrives from its first run on, before it is made the active one. A
# correction recorded without a classifier has no version, and concatenating its missing fields gives NULL.
_VERSION_STARTS_SQL = f"""
    SELECT MIN(json_extract(attributes,'$.classified_at')) FROM outcome_events
    WHERE event_name='{CORRECTION_EVENT}' AND {version_key_sql('attributes')} IS NOT NULL
    GROUP BY {version_key_sql('attributes')} ORDER BY 1
"""


def _since(db: sqlite3.Connection, zone: str) -> date | None:
    first = db.execute(FIRST_ASKED_SQL).fetchone()[0]
    return None if first is None else _day(first, zone)


def _day(stored: str, zone: str) -> date:
    return utc_storage_datetime(stored).astimezone(parse_zone(zone)).date()


def _midnight(day: date, zone: str) -> str:
    """When one of the viewer's days begins, in the form ``_MINUTE`` gives a stored timestamp."""
    return local_midnights([day], parse_zone(zone))[0][0].strftime("%Y-%m-%d %H:%M")


def correction_trend(db: sqlite3.Connection, user_id: str, scope: MeasurementScope, grain: Grain) -> dict[str, Any]:
    """Corrections, list rows and accepted outcomes in each completed period since the install's first correction."""
    since = _since(db, grain.zone)
    if since is None:
        return {"since": None, "periods": [], "pending": None, "breaks": []}
    first = since.isoformat()
    periods = [period for period in grain.served if grain.period_end(period) >= first]
    # From the first period drawn to the end of the last: nothing outside them is counted.
    drawn = (max(periods[0], first), grain.current) if periods else (first, first)
    params = query_params({**scope.params(user_id), "grain": grain}) | {
        name: _midnight(date.fromisoformat(day), grain.zone) for name, day in zip(("from", "to"), drawn, strict=True)}
    made = {row["period"]: row for row in db.execute(LISTED + f"""
        SELECT {grain.bucket('l.made_at')} AS period,COUNT(DISTINCT l.subject_key) AS corrections,COUNT(*) AS listed
        FROM listed l WHERE {_MADE_AT}>=:from AND {_MADE_AT}<:to GROUP BY period
    """, params)}
    outcomes = {row["period"]: row["outcomes"] for row in db.execute(scope_cte() + outcome_ctes(grain) + f"""
        SELECT period,COUNT(*) AS outcomes FROM outcome_rows WHERE {_MINUTE.format('settled_at')}>=:from GROUP BY period
    """, params)}
    return {
        "since": first,
        "periods": [{
            "start": max(period, first), "end": grain.period_end(period),
            "corrections": made[period]["corrections"] if period in made else 0,
            "rows": made[period]["listed"] if period in made else 0, "outcomes": outcomes.get(period, 0),
        } for period in periods],
        "pending": None if periods else {"start": first, "end": grain.period_end(grain.current)},
        "breaks": [{"on": on} for on in _breaks(db, grain.zone)],
    }


def _breaks(db: sqlite3.Connection, zone: str) -> list[str]:
    """Each day a classifier version other than the first began to judge."""
    starts = [row[0] for row in db.execute(_VERSION_STARTS_SQL)]
    return sorted({_day(start, zone).isoformat() for start in starts[1:]})


def period_list(
    db: sqlite3.Connection, user_id: str, scope: MeasurementScope, start: date, kind: str, zone: str,
    *, limit: int, offset: int, private: LocalOnly,
) -> dict[str, Any]:
    """One page of everything made in the period that holds ``start``, each row with the list it is in."""
    since = _since(db, zone)
    first = start if kind == "days" else start - timedelta(days=start.weekday())
    if since is None or first > local_today(parse_zone(zone)):  # nothing was asked about yet, or the period hasn't begun
        return {"items": [], "next_offset": None}
    after = first + timedelta(days=1 if kind == "days" else 7)
    params = {**scope.params(user_id), "from": _midnight(max(first, since), zone), "to": _midnight(after, zone),
              "limit": limit + 1, "offset": offset}
    found = db.execute(list_sql(f"{_MADE_AT}>=:from AND {_MADE_AT}<:to"), params).fetchall()
    rows = found[:limit]
    return {
        "items": [{**item, "bucket": row["bucket"]} for row, item in zip(rows, list_items(db, rows, private), strict=True)],
        "next_offset": offset + limit if len(found) > limit else None,
    }
