"""Identify person submits and agent commands that can write a page value."""
from __future__ import annotations

from typing import Mapping, Sequence

_NO_VALUE_COMMANDS = frozenset({
    "click", "dblclick", "hover", "focus", "scroll", "scrollintoview", "get", "is", "snapshot", "screenshot",
    "wait", "tab", "open", "goto", "navigate", "back", "forward", "reload",
})


def is_submit(kind: object, event: Mapping[str, object]) -> bool:
    """Whether a pane input is the person's own mouse press or Enter key press."""
    if kind == "input_mouse":
        return event.get("eventType") == "mousePressed"
    return kind == "input_keyboard" and event.get("eventType") in {"keyDown", "rawKeyDown"} and event.get("key") == "Enter"


def writes_value(args: Sequence[str]) -> bool:
    """Whether an agent command can put a value into a field.

    Capture marks the document before every such command runs.
    """
    if not args:
        return False
    # wait --fn runs a page script, which can set a field.
    return args[0] not in _NO_VALUE_COMMANDS or args[0] == "wait" and "--fn" in args
