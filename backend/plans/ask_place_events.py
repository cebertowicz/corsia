"""The two outcome events the ask-place writer records, and their declared attributes.

``activity.ask.placed``: every side write or clear, in the writer's transaction, with the row's
sides after the write, who wrote it and ``at``. Keyed on ask + writer + the write's own instant, so
an Undo that restores an old ``person_set_at`` is its own event.

``activity.ask.exit``: one per exit, written by ``end()`` in the settle transaction, carrying the
row's sides exactly as stored plus ``left_at`` and the caller's ``how``/``by``/``raised_at``. Keyed on
ask + ``left_at``. Measurement derives which section the ask left from the sides, ``left_at`` and the
stored zone; no placement rule runs on a settle path.

An empty side's keys are left out, never sent as null (a null fails ``accepts()`` and is dropped).
A source's ``raised_at`` is often stored naive (UTC by the storage rule); it is sent with its zone,
since the declared instant pattern drops one without.
The events' declared attributes live in ``infra.ask_place_event_attributes``.
"""

from __future__ import annotations

import hashlib
from typing import Any, Mapping

from infra.ask_place_event_attributes import EXIT, PLACED, SIDE_COLUMNS


def sides_of(row: Mapping[str, Any] | None) -> dict[str, Any]:
    """The row's stored sides, empty ones left out."""
    if not row:
        return {}
    return {column: row[column] for column in SIDE_COLUMNS if row[column] is not None}


def _person(user_id: str | None) -> str:
    """The person's part of a key: a digest, so an account id never reads as a credential."""
    return hashlib.sha256(user_id.encode()).hexdigest()[:16] if user_id else "-"


def _instant(value: Any) -> str | None:
    """A stored instant with its zone; naive means UTC. None when it does not parse."""
    from infra.time import utc_storage_datetime

    try:
        return utc_storage_datetime(str(value)).isoformat() if value else None
    except ValueError:
        return None


def record_placed(db, *, user_id: str, ask_key: str, kind: str, writer: str, at: str,
                  row: Mapping[str, Any] | None) -> None:
    """Record one placement write, with every side as it stands after it."""
    from infra.outcome_events import record_outcome_event

    record_outcome_event(
        db, dedupe_key=f"{PLACED}:{_person(user_id)}:{ask_key}:{writer}:{at}", event_name=PLACED,
        source="corsia", provenance="instrumented", ts=at, subject_key=ask_key,
        attributes={**sides_of(row), "kind": kind, "writer": writer, "at": at},
    )


def record_exit(db, *, user_id: str | None, ask_key: str, kind: str, left_at: str,
                row: Mapping[str, Any] | None, cause: Mapping[str, Any]) -> None:
    """Record an ask leaving Activity, with where it sat and why it left."""
    from infra.outcome_events import record_outcome_event

    extra = {key: value for key, value in {**cause, "raised_at": _instant(cause.get("raised_at"))}.items()
             if value is not None}
    record_outcome_event(
        db, dedupe_key=f"{EXIT}:{_person(user_id)}:{ask_key}:{left_at}", event_name=EXIT,
        source="corsia", provenance="instrumented", ts=left_at, subject_key=ask_key,
        attributes={**sides_of(row), "kind": kind, "left_at": left_at, **extra},
    )
