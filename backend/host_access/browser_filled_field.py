"""Which commands run once a field was filled or shown on a visit; browser_control applies the refusal."""
from __future__ import annotations

import re


# Once a password step ends on its own visit (done, declined, or its field hidden), any field on that visit may
# display what the person typed: a text-type field, a show-password toggle, or one that swaps the field for a
# new text input the probe can't tell from any other. So for the rest of the visit only commands that never
# render a field's value or run a page script run, even after the field is gone.
_FILLED_FIELD_COMMANDS = frozenset({
    "open", "back", "forward", "reload", "click", "dblclick", "hover", "focus", "fill", "type", "press",
    "select", "check", "uncheck", "scroll", "scrollintoview", "tab", "is",
    # Sets files on a file field: it renders no field's value and runs no agent script.
    "upload",
    # Only session teardown checks with close (an agent's own close is refused before any page check).
    "close",
})
_FILLED_FIELD_GETS = frozenset({"title", "url", "text", "count", "attr", "box", "styles"})
# wait's options that take one operand and run no script; --fn evaluates one and --download writes a file.
_FILLED_FIELD_WAIT_OPTIONS = frozenset({"--load", "--url", "--text", "--state"})
_FILLED_FIELD_SNAPSHOTS = frozenset({("snapshot",), ("snapshot", "-i")})
# The commands that only list the open tabs; `tab <ref>` switches and `tab new`/`tab close` change them.
_TAB_LISTS = frozenset({("tab",), ("tab", "list")})
# Where each command takes its element. A CSS selector can test a value attribute some frameworks keep in step
# with what was typed (input[value^=a]), so any command's match or failure would answer it; a snapshot ref can't.
_FILLED_FIELD_TARGET_AT = {"click": 1, "dblclick": 1, "hover": 1, "focus": 1, "fill": 1, "type": 1, "select": 1,
                           "check": 1, "uncheck": 1, "scrollintoview": 1, "get": 2, "is": 2, "upload": 1}
_SNAPSHOT_REF = re.compile(r"@e\d+")


def _filled_field_allows(args: tuple[str, ...]) -> bool:
    at = _FILLED_FIELD_TARGET_AT.get(args[0])
    if at is not None and len(args) > at and not _SNAPSHOT_REF.fullmatch(args[at]):
        return False
    if args[0] == "snapshot":
        return tuple(args) in _FILLED_FIELD_SNAPSHOTS
    if args[0] == "get":
        if args[1:2] == ("attr",):
            return len(args) == 4 and args[3].strip().casefold() != "value"
        return len(args) >= 2 and args[1] in _FILLED_FIELD_GETS
    if args[0] == "wait":
        position = 1
        while position < len(args):
            if args[position] in _FILLED_FIELD_WAIT_OPTIONS:
                # An operand that looks like an option (wait --text --fn ...) may parse as one.
                if position + 1 >= len(args) or args[position + 1].startswith("-"):
                    return False
                position += 2
            elif args[position].startswith("-") or not (
                    args[position].isdigit() or _SNAPSHOT_REF.fullmatch(args[position])):
                return False
            else:
                position += 1
        return True
    return args[0] in _FILLED_FIELD_COMMANDS
