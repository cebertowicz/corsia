"""Sync-time checks of a KPI's own fields: their names, the ``alert``, ``better`` and ``review`` values, and that
no field which groups, ranks, joins or prices rows by one attribute names an attribute that holds a list.

The moves job skips a KPI whose fields it cannot use, in silence, so sync refuses the file instead. That job reads
``ALERTING`` and ``BETTER`` from here, so the two accept the same values. Pure, like ``infra.measure_level_rules``:
``infra.measure_validation`` supplies how to raise a refusal at a file path.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

Refuse = Callable[[tuple[Any, ...], str], ValueError]  # (file path, message) -> the refusal to raise
KindOf = Callable[[str, Any], Any]  # (event, attribute) -> its declared kind text, an enum mapping, or None
_ONE_VALUE = ("distinct", "attr", "cost_of", "sum")  # operand fields that read one value from each row

_FIELDS = ("title", "unit", "better", "formula", "num", "den", "min_n", "coverage", "target", "review",
           "settle_days", "alert", "can_decide", "decides_as")
ALERTING = ("wake", "digest")  # the alerts that need a review and a better line to act on
BETTER = ("higher", "lower")
_ALLOWED = {"alert": (*ALERTING, "off"), "better": BETTER}


def _choices(values: tuple[str, ...]) -> str:
    return f"{', '.join(values[:-1])} or {values[-1]}"


def check_kpi_fields(name: str, spec: dict[str, Any], refuse: Refuse) -> None:
    """Raise on an unknown field, a value the moves job cannot use, or an alert with nothing to compare to."""
    path = ("kpis", name)
    for field in spec:
        if field not in _FIELDS:
            raise refuse((*path, field), f"kpi {name} has an unknown field {field}; use {_choices(_FIELDS)}.")
    for field, allowed in _ALLOWED.items():
        value = spec.get(field)
        if value is not None and value not in allowed:
            raise refuse((*path, field), f"kpi {name} {field} {value!r} is not one of {', '.join(allowed)}. Use {_choices(allowed)}.")
    alert, review = spec.get("alert"), spec.get("review")
    if review is not None and (isinstance(review, bool) or not isinstance(review, (int, float)) or not math.isfinite(review)):
        raise refuse((*path, "review"), f"kpi {name} review {review!r} is not a finite number. Use a number, or remove review.")
    for field in ("review", "better"):
        if alert in ALERTING and spec.get(field) is None:
            raise refuse(path, f"kpi {name} has alert: {alert} but no {field} line. Add {field}: <value>, or set alert: off.")


def check_one_value_fields(name: str, spec: dict[str, Any], event_names: Callable[[Any], list[str]],
                           kind_of: KindOf, refuse: Refuse) -> None:
    """Raise when a field that needs one value from each row names a list.

    The evaluator can't group or rank a list. It raises, and that fails every KPI of the agent, not only this one.
    ``latest``, ``first``, ``per`` and ``where`` already accept only id and enum attributes.
    """
    coverage = spec.get("coverage")
    coverage = coverage if isinstance(coverage, dict) else {}
    places: dict[tuple[Any, ...], Any] = {("num",): spec.get("num"), ("den",): spec.get("den"),
                                          ("coverage", "of"): coverage.get("of"), ("coverage", "labelled"): coverage.get("labelled")}
    covered = [event for place, operand in places.items() if place != ("den",) for event in event_names(operand)]
    named: list[tuple[tuple[Any, ...], Any, list[str]]] = [(("coverage", "by"), coverage.get("by"), covered)]
    for place, operand in places.items():
        if not isinstance(operand, dict):
            continue
        events = event_names(operand)
        named += [((*place, field), operand[field], events) for field in _ONE_VALUE if field in operand]
        clauses = operand.get("match")
        named += [((*place, "match", index, "on"), clause.get("on"), events + event_names(clause))
                  for index, clause in enumerate(clauses if isinstance(clauses, list) else []) if isinstance(clause, dict)]
    for path, key, events in named:
        if any(kind_of(event, key) == "id_records" for event in events):
            raise refuse(("kpis", name, *path), f"kpi {name} {path[-1]} names {key}, which holds a list. Name an attribute that holds one value.")
