"""The two outcome events the ask-place writer records, and their declared attributes.

``activity.ask.placed``: every side write or clear, in the writer's transaction, with the row's
sides after the write, who wrote it and ``at``. Keyed on ask + writer + the write's own instant, so
an Undo that restores an old ``person_set_at`` is its own event.

``activity.ask.left``: one per exit, written by ``end()`` in the settle transaction, carrying the
row's sides exactly as stored plus ``left_at`` and the caller's ``how``/``by``/``raised_at``. A
per-document ask (``review:``, ``doc:``) leaves once per instance, so its exit is keyed on ask +
person + instance and a second settle path closing the same instance records nothing new; any other
ask's exit is keyed on ask + person + ``left_at``.

Both carry ``ask_instance`` for a per-document ask (the instance the event is about, so a reader
chaining placed to left joins one instance, never two) and ``time_zone``, the person's zone as the
Activity read used it at that moment. Measurement derives which section an ask left from the sides,
``left_at`` and that ``time_zone``; no placement rule runs on a settle path. An exit with no stored
row and no known person carries no zone: with no side it has no date for a zone to read.
``agent_thread_id`` (the asking agent) and ``project_id`` ride the event's own columns when the
caller already has them.

An empty side's keys are left out, never sent as null (a null fails ``accepts()`` and is dropped).
A source's ``raised_at`` is often stored naive (UTC by the storage rule); it is sent with its zone,
since the declared instant pattern drops one without.
The events' declared attributes live in ``infra.ask_place_event_attributes``.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Mapping

from infra.ask_place_event_attributes import LEFT, PLACED, SIDE_COLUMNS


@dataclass(frozen=True)
class Source:
    """What the writer or settle path knows about the ask's origin, for the event's own columns."""

    agent_thread_id: str | None = None
    project_id: str | None = None


NO_SOURCE = Source()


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


def _present(values: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def record_placed(db, *, user_id: str, ask_key: str, kind: str, writer: str, at: str,
                  row: Mapping[str, Any] | None, instance: str | None, time_zone: str,
                  source: Source = NO_SOURCE):
    """Record one placement write, with every side as it stands after it."""
    from infra.outcome_events import record_outcome_event

    return record_outcome_event(
        db, dedupe_key=f"{PLACED}:{_person(user_id)}:{ask_key}:{writer}:{at}", event_name=PLACED,
        source="corsia", provenance="instrumented", ts=at, subject_key=ask_key,
        agent_thread_id=source.agent_thread_id, project_id=source.project_id,
        attributes={**sides_of(row), "kind": kind, "writer": writer, "at": at,
                    **_present({"ask_instance": instance, "time_zone": time_zone})},
    )


def record_left(db, *, user_id: str | None, ask_key: str, kind: str, left_at: str,
                row: Mapping[str, Any] | None, cause: Mapping[str, Any], instance: str | None,
                time_zone: str | None, source: Source = NO_SOURCE):
    """Record an ask leaving Activity, with where it sat and why it left."""
    from infra.outcome_events import record_outcome_event

    extra = _present({**cause, "raised_at": _instant(cause.get("raised_at")),
                      "ask_instance": instance, "time_zone": time_zone})
    moment = instance if instance is not None else left_at
    return record_outcome_event(
        db, dedupe_key=f"{LEFT}:{_person(user_id)}:{ask_key}:{moment}", event_name=LEFT,
        source="corsia", provenance="instrumented", ts=left_at, subject_key=ask_key,
        agent_thread_id=source.agent_thread_id, project_id=source.project_id,
        attributes={**sides_of(row), "kind": kind, "left_at": left_at, **extra},
    )
