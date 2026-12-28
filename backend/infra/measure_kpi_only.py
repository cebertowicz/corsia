"""The KPI-only measures file: KPIs over the events CORSIA already records, and nothing else.

Pure, like ``infra.measure_level_rules``: ``infra.measure_validation`` supplies how to raise a refusal at
a file path, which events an operand names and whether CORSIA records one, so this module imports nothing
from it and the two never import each other.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

# What a file with no events of its own is told: the KPI-only path, and what to declare instead of neither.
EVENTS_REFUSAL = (
    "events must declare at least one event. A file with no events may declare kpis only, over events "
    "CORSIA records; add events: <namespace>.<name> with attributes and dedupe, or add a kpi over a "
    "platform event such as document.comment.posted."
)
EventNames = Callable[[Any], list[str]]  # (operand) -> the event names it reads
PlatformEvent = Callable[[Any], bool]  # (name) -> whether CORSIA records that name itself
Refuse = Callable[[tuple[Any, ...], str], ValueError]  # (file path, message) -> the refusal to raise


# (the position a refusal names, the operand, the key path its line is read from). The path is the operand's
# own place in the file, so a refusal over a nested operand names that operand's line, not its KPI's.
Position = tuple[str, Any, tuple[str, ...]]


def _positions(spec: dict[str, Any]) -> list[Position]:
    """Every operand a KPI reads, each with the position a refusal names."""
    positions: list[Position] = [("num", spec.get("num"), ("num",)), ("den", spec.get("den"), ("den",))]
    coverage = spec.get("coverage")
    if isinstance(coverage, dict):
        positions += [(f"coverage.{key}", coverage.get(key), ("coverage", key)) for key in ("of", "labelled")]
    for position, operand, keys in list(positions):  # a match clause may sit under any of the four operands
        clauses = operand.get("match") if isinstance(operand, dict) else None
        if isinstance(clauses, list):
            positions += [(f"{position}.match[{index}]", clause, (*keys, "match", index))
                          for index, clause in enumerate(clauses) if isinstance(clause, dict)]
    return [entry for entry in positions if isinstance(entry[1], dict)]  # an operand the KPI does not have is not read


def check_kpi_only(data: dict[str, Any], namespace: str, event_names: EventNames,
                   platform_event: PlatformEvent, refuse: Refuse) -> None:
    """Raise unless this file is KPIs over events CORSIA records; a lane's health file is one.

    Every operand is held to it — num, den, coverage.of, coverage.labelled and each match clause — because
    each one reads rows: an operand over an event nobody records reads none, and an operand that names no
    event names nothing this file could declare either.
    """
    kpis = data.get("kpis")
    if not isinstance(kpis, dict) or not kpis:
        raise refuse(("events",), EVENTS_REFUSAL)
    for name, spec in kpis.items():
        if not isinstance(spec, dict):
            continue
        for position, operand, keys in _positions(spec):
            names, path = event_names(operand), ("kpis", name, *keys)
            if not names:
                raise refuse(path, f"kpi {name} {position} names no event; a file with no events needs every "
                                   f"operand to point at an event CORSIA records, or declare "
                                   f"events: {namespace}.<name> with attributes and dedupe.")
            for event in names:
                if not platform_event(event):
                    raise refuse(path, f"kpi {name} {position} names {event}, which this file does not declare "
                                       f"and CORSIA does not record; declare it under "
                                       f"events: {namespace}.<name> with attributes and dedupe, or point "
                                       f"{position} at an event CORSIA records.")
