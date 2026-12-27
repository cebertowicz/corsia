"""Stable identifiers for comments carried by a chat input, and for what they are made on."""

from __future__ import annotations

import re
from typing import TypeGuard

CID_PATTERN = r"c[1-9][0-9]*\.[1-9][0-9]*"
_CID = re.compile(CID_PATTERN)


# A comment is made on an agent message, named by its id, or on a task or decision in Activity,
# named by its key there. No message id starts with one of these.
ITEM_PREFIXES = ("task:", "decision:")


def is_item_key(value: object) -> TypeGuard[str]:
    """Whether a comment's target is a task or a decision, not a message."""
    return isinstance(value, str) and any(
        value.startswith(prefix) and len(value) > len(prefix) for prefix in ITEM_PREFIXES
    )


def item_target_sql(column: str) -> str:
    """``is_item_key`` as SQL, for a stored target."""
    return "(" + " OR ".join(f"{column} GLOB '{prefix}?*'" for prefix in ITEM_PREFIXES) + ")"


def format_cid(input_order: int, position: int) -> str:
    return f"c{input_order}.{position}"


# Any start of a cid becomes a whole one by appending some ending of the smallest cid.
_SMALLEST = format_cid(1, 1)
_COMPLETIONS = tuple(_SMALLEST[index:] for index in range(len(_SMALLEST) + 1))


def could_start_cid(text: str) -> bool:
    """Whether ``text`` is a cid or the start of one."""
    return any(_CID.fullmatch(text + completion) for completion in _COMPLETIONS)


def parse_cid(value: object) -> tuple[int, int] | None:
    if not isinstance(value, str):
        return None
    match = _CID.fullmatch(value)
    if match is None:
        return None
    try:
        order, position = value[1:].split(".")
        return int(order), int(position)
    except ValueError:
        return None
