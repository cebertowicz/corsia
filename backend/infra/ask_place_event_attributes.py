"""The declared attributes of the two Activity placement events (``plans.ask_place_events``).

Kept here, beside the allowlist that spreads them in (``infra.outcome_event_attributes``), so the
allowlist loads without loading plans.
"""

from __future__ import annotations

from typing import Any

PLACED = "activity.ask.placed"
LEFT = "activity.ask.left"

WRITERS = ("person", "lead", "asker", "platform")
HOWS = ("acted", "settled_elsewhere", "withdrawn")
BYS = ("person", "agent", "platform")
KINDS = ("task", "review", "decision", "held-reply", "approval", "draft", "doc")

DATE_PATTERN = r"\d{4}-\d{2}-\d{2}"
INSTANT_PATTERN = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?(Z|[+-]\d{2}:\d{2})"
#: An IANA zone name as the zone database spells it ("UTC", "America/Los_Angeles", "Etc/GMT+8").
ZONE_PATTERN = r"[A-Za-z][A-Za-z0-9_+-]{0,40}(/[A-Za-z0-9][A-Za-z0-9_+-]{0,40}){0,2}"

#: The stored sides an event carries, each with its attribute kind.
SIDE_COLUMNS = {
    "person_place": "place", "person_until": "date", "person_set_at": "instant",
    "lead_place": "place", "lead_until": "date", "lead_id": "id", "lead_set_at": "instant",
    "asker_due": "date", "asker_set_at": "instant",
}


def attributes(id_attr, enum_attr, pattern_attr) -> dict[str, dict[str, Any]]:
    """Both events' allowlists; ``infra.outcome_event_attributes`` spreads this in."""
    kinds = {
        "place": lambda: enum_attr("later", "today"),
        "date": lambda: pattern_attr(DATE_PATTERN),
        "instant": lambda: pattern_attr(INSTANT_PATTERN),
        "id": id_attr,
    }
    sides = {column: kinds[kind]() for column, kind in SIDE_COLUMNS.items()}
    common = {**sides, "kind": enum_attr(*KINDS), "ask_instance": id_attr(), "time_zone": pattern_attr(ZONE_PATTERN)}
    return {
        PLACED: {**common, "writer": enum_attr(*WRITERS), "at": pattern_attr(INSTANT_PATTERN)},
        LEFT: {
            **common, "left_at": pattern_attr(INSTANT_PATTERN),
            "how": enum_attr(*HOWS), "by": enum_attr(*BYS), "raised_at": pattern_attr(INSTANT_PATTERN),
            "agent_later": enum_attr("true", "false"),
        },
    }
