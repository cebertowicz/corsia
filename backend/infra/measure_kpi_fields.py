"""Sync-time check of a KPI's own fields: their names, and the ``alert``, ``better`` and ``review`` values.

The moves job skips a KPI whose fields it cannot use, in silence, so sync refuses the file instead. That job reads
``ALERTING`` and ``BETTER`` from here, so the two accept the same values. Pure, like ``infra.measure_level_rules``:
``infra.measure_validation`` supplies how to raise a refusal at a file path.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

Refuse = Callable[[tuple[Any, ...], str], ValueError]  # (file path, message) -> the refusal to raise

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
