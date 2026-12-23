"""Take one OTLP logs body for one agent: decode it, decide each record, and write.

The one path from a body to stored measures, shared by the loopback receiver and the relay
connection. Each caller answers for its own transport: who the agent is, how a refusal is
sent back, and whether to wait or refuse when CORSIA is restarting.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from events.intake import MeasureStamps, admit_event, emitted_event_id
import infra.otlp_admission as admission
import infra.otlp_decode as decode
from infra.database import get_db
from infra.db_async import run_in_db, run_off_db, run_read
from infra.otlp_state import CAPS, RECORDS_PER_REQUEST


class TooManyRecords(ValueError):
    """The body holds more records than one request may."""

    def __init__(self, count: int) -> None:
        super().__init__(f"more than {RECORDS_PER_REQUEST} records in one request; send smaller batches")
        self.count = count


class OverCap(Exception):
    """The agent is over its records for this minute; nothing was written."""

    def __init__(self, wait: int) -> None:
        super().__init__("too many records this minute")
        self.wait = wait


@dataclass(frozen=True)
class Admitted:
    """A decoded body whose records are counted against the agent's minute. Writing it again costs nothing more."""

    request: Any
    records: int


@dataclass(frozen=True)
class Taken:
    """What became of a body: how many records it held, and each refusal's text by position."""

    records: int
    refused: dict[int, str]


def _parse(body: bytes, content_type: str) -> tuple[Any, int]:
    request = decode.parse(body, content_type)
    return request, decode.count_records(request)


def _lookup(agent: str, wire: list[decode.WireRecord]) -> admission.Lookup:
    return admission.read_lookup(get_db(), agent, wire)


async def admit(agent: str, body: bytes, content_type: str) -> Admitted:
    """Decode one body and count its records against the agent's minute, once.

    Raises :class:`decode.MalformedRequest` or :class:`TooManyRecords` for a body that will never be
    accepted, and :class:`OverCap` for one that will be once the minute has passed.
    """
    request, count = await run_off_db(_parse, body, content_type)
    if count > RECORDS_PER_REQUEST:
        raise TooManyRecords(count)
    if count and (wait := CAPS.charge_records(agent, count)) is not None:
        raise OverCap(wait)
    return Admitted(request, count)


async def take(agent: str, admitted: Admitted, *, measurement_only: bool = False) -> Taken:
    """Write every record ``agent`` may send and refuse the rest, one by one. Safe to call again if it raises.

    With ``measurement_only``, an event declared to reach event intake (``use: route`` or ``both``)
    is refused at the moment of writing, so what arrives this way can't start agent work directly.
    """
    wire = await run_off_db(decode.records, admitted.request)
    lookup = await run_read(_lookup, agent, wire)
    workflows = await run_off_db(admission.workflow_stamps, agent, wire)
    items = await run_off_db(admission.prepare, agent, wire, lookup, workflows)
    refused = await run_in_db(
        admission.write_batch, agent, lookup.project_id, lookup.uses, items, measurement_only=measurement_only,
    )
    if not measurement_only:
        for position, item in enumerate(items):
            if item.route and (text := await _route(agent, lookup.project_id, item)) is not None:
                refused[position] = text
    return Taken(admitted.records, refused)


async def _route(agent: str, project_id: str | None, item: admission.Item) -> str | None:
    """Hand a ``route`` or ``both`` record to event intake as an emitter's event; the refusal text, or None."""
    assert item.name is not None and item.attributes is not None
    identity = hashlib.sha256(
        json.dumps([agent, item.name, item.ts, item.run_id, item.subject, item.attributes],
                   sort_keys=True, default=str).encode()
    ).hexdigest()
    stamps = MeasureStamps(
        source=admission.SOURCE, provenance=admission.PROVENANCE, run_id=item.run_id,
        workflow_ref=item.workflow_ref, workflow_version=item.workflow_version, project_id=project_id,
        ts=item.ts, subject_key=item.subject,
    )
    result = await admit_event(
        event_type=item.name, facts=item.attributes, origin="emitter", producer=agent,
        event_id=emitted_event_id(item.name, identity), stamps=stamps,
    )
    return None if result.refusal is None else f"{item.name}: {result.refusal.text}; the record was dropped."
