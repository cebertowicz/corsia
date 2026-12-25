"""The daily movement report: typed payload, validator, and routing to its owner.

A report producer hands the platform one report per scope per day through
:func:`deliver_movement_report`. Today that is ``jobs.kpi_thresholds`` alone; the
person-attention, cost and verdict cases below are the contract for moves a later
producer adds to that same report, never a second report on the same key.
Nothing else is needed to route it. The report goes to the scope's conductor
as a passive digest note, or as a wake when ``breach`` is true. The workspace
scope reaches the CORSIA agent; a project scope reaches that project's
conductor. The owner is resolved from the current designation at delivery
time (a designation rule), never from a stored thread id, so a designation
move reaches the new owner with the next report.

An ``agent:<thread id>`` scope goes straight to that thread (a direct target,
no designation rule) and every move's ``owner_agent`` must be that thread. An
owner that is inactive or deleted at delivery is dead-lettered as
``owner_inactive``.

Payload contract (all keys required; any other shape raises
:class:`MalformedMovementReport`)::

    {
      "scope": "workspace" | "<project id>" | "agent:<thread id>",
      "report_date": "YYYY-MM-DD",
      "breach": bool,        # true wakes the recipient. In an agent: scope it is
                             # true when any KPI move has alert: wake or any move
                             # is a Revert, or a Retire: didn't help, verdict. In a
                             # project or workspace report it is true for
                             # person-attention or cost moves, plus a Revert verdict
                             # (or a lesson's Retire: didn't help) whose owner is
                             # none, stopped or retired (a paused owner is held,
                             # not routed). Other agent KPI moves are listed there
                             # with breach false, so a KPI breach never wakes the
                             # conductor too.
      "moves": [             # empty on a no-move day
        {
          "series_id": str,
          "owner_agent": str,          # thread id of the series' owner
          "value": number,             # the reading that moved
          "normal_range": [low, high], # the series' own range, low <= high;
                                       # high null: no upper limit
          "preceding_changes": [       # changes in the window before the move
            {"kind": "instruction"|"skill"|"workflow"|"model"|"roster",
             "ref": str,               # path or id
             "at": "<ISO-8601 timestamp>"}
          ]
        }
      ]
    }

``preceding_changes`` records what happened before a move. It is never a
cause. A report is one event per scope per day (idempotent on that key), so a
repeat delivery is a no-op.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from events import report_payload
from events.connectors.measurement import AGENT_SCOPE_PREFIX, MOVEMENT_DIGEST_EVENT
from events.platform import PlatformDelivery
from events.report_delivery import deliver_direct_report_sync, deliver_measurement_report_sync
from infra.db_async import run_in_db_unless_owned

CHANGE_KINDS = ("instruction", "skill", "workflow", "model", "roster")


class MalformedMovementReport(ValueError):
    """A report that does not meet the payload contract; nothing is delivered."""


def agent_scope_thread(scope: str) -> str | None:
    """The thread id an ``agent:<thread id>`` scope names, or None for any other scope."""
    return scope[len(AGENT_SCOPE_PREFIX):] if scope.startswith(AGENT_SCOPE_PREFIX) else None


def _text(value: Any, what: str) -> str:
    return report_payload.text(value, what, MalformedMovementReport)


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MalformedMovementReport(f"{what} must be a number")
    return value


def _keys(raw: Any, required: set[str], what: str) -> Mapping[str, Any]:
    return report_payload.exact_keys(raw, required, what, MalformedMovementReport)


@dataclass(frozen=True)
class PrecedingChange:
    """One journaled change that happened before a move (never a cause)."""

    kind: str
    ref: str
    at: str

    @classmethod
    def parse(cls, raw: Any) -> PrecedingChange:
        raw = _keys(raw, {"kind", "ref", "at"}, "preceding change")
        kind = _text(raw["kind"], "change kind")
        if kind not in CHANGE_KINDS:
            raise MalformedMovementReport(
                f"change kind {kind!r} not one of {list(CHANGE_KINDS)}")
        at = _text(raw["at"], "change timestamp")
        try:
            datetime.fromisoformat(at)
        except ValueError as exc:
            raise MalformedMovementReport(
                f"change timestamp {at!r} is not ISO-8601") from exc
        return cls(kind, _text(raw["ref"], "change ref"), at)


@dataclass(frozen=True)
class Move:
    """One series that moved outside its own normal range."""

    series_id: str
    owner_agent: str
    value: float
    normal_range: tuple[float, float | None]
    preceding_changes: tuple[PrecedingChange, ...]

    @classmethod
    def parse(cls, raw: Any) -> Move:
        raw = _keys(raw, {"series_id", "owner_agent", "value", "normal_range",
                          "preceding_changes"}, "move")
        bounds = raw["normal_range"]
        if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
            raise MalformedMovementReport("normal_range must be [low, high]")
        low = _number(bounds[0], "normal_range low")
        high = None if bounds[1] is None else _number(bounds[1], "normal_range high")
        if high is not None and low > high:
            raise MalformedMovementReport("normal_range low exceeds high")
        changes = raw["preceding_changes"]
        if not isinstance(changes, (list, tuple)):
            raise MalformedMovementReport("preceding_changes must be a list")
        return cls(
            _text(raw["series_id"], "series_id"),
            _text(raw["owner_agent"], "owner_agent"),
            _number(raw["value"], "value"), (low, high),
            tuple(PrecedingChange.parse(c) for c in changes),
        )

    def as_payload(self) -> dict[str, Any]:
        return {
            "series_id": self.series_id, "owner_agent": self.owner_agent,
            "value": self.value, "normal_range": list(self.normal_range),
            "preceding_changes": [
                {"kind": c.kind, "ref": c.ref, "at": c.at}
                for c in self.preceding_changes],
        }


@dataclass(frozen=True)
class MovementReport:
    """One scope's report for one day."""

    scope: str
    report_date: str
    breach: bool
    moves: tuple[Move, ...]

    @classmethod
    def parse(cls, raw: Any) -> MovementReport:
        raw = _keys(raw, {"scope", "report_date", "breach", "moves"}, "report")
        day = report_payload.report_date(raw["report_date"], MalformedMovementReport)
        if not isinstance(raw["breach"], bool):
            raise MalformedMovementReport("breach must be true or false")
        if not isinstance(raw["moves"], (list, tuple)):
            raise MalformedMovementReport("moves must be a list")
        moves = tuple(Move.parse(m) for m in raw["moves"])
        if raw["breach"] and not moves:
            raise MalformedMovementReport("a breach report needs at least one move")
        scope = _text(raw["scope"], "scope")
        owner = agent_scope_thread(scope)
        if owner is not None:
            stray = sorted({m.owner_agent for m in moves if m.owner_agent != owner})
            if stray:
                raise MalformedMovementReport(
                    f"an agent report holds only its own agent's moves; {stray} are not {owner}")
        return cls(scope, day, raw["breach"], moves)

    @property
    def report_key(self) -> str:
        return f"{self.scope}:{self.report_date}"

    def as_contract(self) -> dict[str, Any]:
        """The documented payload shape, the form :meth:`parse` accepts."""
        return {
            "scope": self.scope, "report_date": self.report_date,
            "breach": self.breach, "moves": [m.as_payload() for m in self.moves],
        }

    def as_event_payload(self) -> dict[str, Any]:
        return {**self.as_contract(), "report_key": self.report_key}


def validated(report: MovementReport | Mapping[str, Any]) -> MovementReport:
    """Parse a raw report, or re-validate a typed one built by hand."""
    return report_payload.revalidate(report, MovementReport)


def _filter_local_only_paths(report: MovementReport, db: sqlite3.Connection) -> MovementReport:
    """Remove other Local only projects' paths before any event consumer sees them."""
    from infra import config
    from llm.locality import cloud_off_project_ids
    from tools.project_fence import Fence, _project_roots

    cloud_off = cloud_off_project_ids(db=db)
    if not cloud_off:
        return report
    thread = agent_scope_thread(report.scope)
    if thread is not None:
        row = db.execute("SELECT project_id FROM threads WHERE id=?", (thread,)).fetchone()
        own = row[0] if row else None
    else:
        own = None if report.scope == "workspace" else report.scope
    fenced = cloud_off - {own}
    if not fenced:
        return report
    workspace = Path(config.WORKSPACE)
    # A folder no project claims has no id. It counts as Local only while such a project's folder is lost.
    roots = Fence(tuple(_project_roots(
        workspace, db, lambda project, local: local and (project is None or project != own))))

    def visible(change: PrecedingChange) -> bool:
        path = Path(change.ref).expanduser()
        if not path.is_absolute():
            path = workspace / path
        return roots.matching_root(path) is None

    return replace(report, moves=tuple(
        replace(move, preceding_changes=tuple(c for c in move.preceding_changes if visible(c)))
        for move in report.moves
    ))


def deliver_movement_report_sync(
    report: MovementReport | Mapping[str, Any], *, db: sqlite3.Connection | None = None,
) -> list[PlatformDelivery]:
    """Validate, then deliver one report: to the agent an ``agent:`` scope names, else to the scope's conductor."""
    from infra.database import write_transaction

    parsed = validated(report)
    with write_transaction(db, scope="deliver_movement_report") as conn:
        parsed = _filter_local_only_paths(parsed, conn)
        if (thread := agent_scope_thread(parsed.scope)) is not None:
            return deliver_direct_report_sync(
                thread_id=thread, event_type=MOVEMENT_DIGEST_EVENT,
                payload=parsed.as_event_payload(),
                transaction_scope="deliver_movement_report", db=conn)
        return deliver_measurement_report_sync(
            scope=parsed.scope, event_type=MOVEMENT_DIGEST_EVENT,
            payload=parsed.as_event_payload(),
            transaction_scope="deliver_movement_report", db=conn)


async def deliver_movement_report(
    report: MovementReport | Mapping[str, Any], *, db: sqlite3.Connection | None = None,
) -> list[PlatformDelivery]:
    """The producer's one call. Raises :class:`MalformedMovementReport` first."""
    parsed = validated(report)
    return await run_in_db_unless_owned(
        db, deliver_movement_report_sync, parsed, db=db)
