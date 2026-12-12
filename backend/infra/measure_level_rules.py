"""Sync-time rules for the operand fields a ``level`` KPI adds: ``order``, ``per``, ``day`` and a level ``sum``.

These checks are pure. ``infra.measure_validation`` supplies how to read an attribute's declared kind and how
to raise a refusal at a file path, so this module needs nothing from it and the two never import each other.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

KindOf = Callable[[str, Any], Any]  # (event, attribute) -> its declared kind text, an enum mapping, or None
Refuse = Callable[[tuple[Any, ...], str], ValueError]  # (file path, message) -> the refusal to raise


def is_id_or_enum(kind: Any) -> bool:
    return kind == "id" or kind == "enum" or isinstance(kind, dict) and "enum" in kind


def check_order(name: str, operand: dict[str, Any], position: tuple[str, ...], events: Sequence[str],
                kind_of: KindOf, refuse: Refuse) -> None:
    """``order`` picks the top row under ``latest``: it needs latest, and a count or num on every event."""
    if "order" not in operand:
        return
    path = ("kpis", name) + position + ("order",)
    if "latest" not in operand:
        raise refuse(path, f"kpi {name} order needs latest to pick within; add latest: [<attribute>], or remove order.")
    field = operand["order"]
    for event in events:
        if kind_of(event, field) not in ("count", "num"):
            raise refuse(path, f"kpi {name} order needs a count or num attribute declared on every event; name one, or declare {field} as a count or num.")


def check_level_fields(name: str, operand: dict[str, Any], position: tuple[str, ...], formula: Any,
                       events: Sequence[str], kind_of: KindOf, refuse: Refuse) -> None:
    """``per``, ``day`` and a level ``sum`` belong to the num of one formula and to no other."""
    for field in ("per", "day"):
        if field not in operand:
            continue
        path = ("kpis", name) + position + (field,)
        if position != ("num",) or formula != "level":
            raise refuse(path, f"kpi {name} {field} is allowed only on num of a KPI with formula level; remove it from {'.'.join(position)}, or set formula: level.")
        keys = operand[field] if field == "per" else [operand[field]]
        if not isinstance(keys, list) or not 1 <= len(keys) <= 2 or not events or (
                field == "day" and not isinstance(operand[field], str)):
            wanted = (f"kpi {name} per needs one or two id or enum attributes and an event." if field == "per"
                      else f"kpi {name} day needs one id attribute and an event.")
            raise refuse(path, wanted)
        for event in events:
            for key in keys:
                kind = kind_of(event, key)
                if field == "per" and not is_id_or_enum(kind):
                    raise refuse(path, f"kpi {name} per needs id or enum attributes declared on every event.")
                if field == "day" and kind != "id":
                    raise refuse(path, f"kpi {name} day needs an id attribute declared on every event.")
    if formula == "level" and "sum" in operand and position == ("num",):
        path = ("kpis", name) + position + ("sum",)
        for event in events:
            if kind_of(event, operand["sum"]) not in ("count", "num"):
                raise refuse(path, f"kpi {name} sum needs a count or num attribute declared on every event; name one, or declare it as a count or num.")
