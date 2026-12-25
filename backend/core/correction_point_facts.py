"""Which point of a correction a triage or an outcome is about, and its one stored fact.

One correction can make several points. Each has at most one triage and one outcome, held apart by
``outcome_events.dedupe_key``. A withdrawn fact keeps its key and loses its attributes, so the key,
never the ``point`` attribute, says which point a stored row is.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from infra.outcome_event_input import OutcomeInputRefusal

FIRST_POINT = 1


def point_key(event_name: str, subject_key: str, point: int) -> str:
    """The one key of this event for this point. Point 1 has the key facts had before points."""
    key = f"{event_name}:{subject_key}"
    return key if point == FIRST_POINT else f"{key}:point:{point}"


def read_point(value: object) -> int:
    """The point number a call names; none means the correction's one point."""
    if value is None:
        return FIRST_POINT
    if not isinstance(value, int) or isinstance(value, bool) or value < FIRST_POINT:
        raise ValueError("point must be a whole number from 1; leave it out when the correction makes one point")
    return value


def refuse_recorded(db: sqlite3.Connection, event_name: str, subject_key: str, point: int, kind: str) -> None:
    """Refuse a second fact for this point, a withdrawn first one included."""
    row = db.execute(
        "SELECT 1 FROM outcome_events WHERE dedupe_key=?", (point_key(event_name, subject_key, point),),
    ).fetchone()
    if row is not None:
        raise ValueError(_recorded(kind, point))


def _recorded(kind: str, point: int) -> str:
    return (
        f"point {point} of this correction already has its {kind}, which can't be changed. "
        "If this is about another point of the same correction, call again with that point's number in point."
    )


def over_size(kind: str, too_long: str) -> str:
    """The refusal of a fact its store can't hold; ``too_long`` names what to shorten."""
    return f"this {kind} is over the 4 KB one record can hold; nothing was recorded. {too_long}"


def record_point_fact(
    db: sqlite3.Connection, *, event_name: str, kind: str, too_long: str, thread_id: str,
    subject_key: str, point: int, ts: str, attributes: dict[str, Any],
) -> str | None:
    """Store one point's fact whole, or raise so the caller's transaction keeps nothing of it.

    The facts are immutable, so a stored fact missing a field its caller sent would stay wrong.
    ``too_long`` names what to shorten when the fields together pass the store's size limit.
    """
    from infra.outcome_events import record_outcome_event

    try:
        result = record_outcome_event(
            db, dedupe_key=point_key(event_name, subject_key, point), event_name=event_name,
            source="agent", provenance="agent_recorded", ts=ts, subject_key=subject_key,
            agent_thread_id=thread_id, attributes={**attributes, "point": point},
        )
    except OutcomeInputRefusal as exc:
        raise ValueError(over_size(kind, too_long)) from exc
    if not result.inserted:
        raise ValueError(_recorded(kind, point))
    if result.dropped_keys:
        raise ValueError(
            f"{', '.join(result.dropped_keys)} was not accepted (over 500 characters, an id with a space, "
            "or credential-like text); nothing was recorded. Correct it and call again."
        )
    return result.event_id
