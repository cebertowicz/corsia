"""Hide what was typed into a snapshot's fields; browser_control decides when a snapshot needs it."""
from __future__ import annotations

import ctypes
import json
import re
import unicodedata
from dataclasses import dataclass, field, replace

from host_access import browser_cli

# One snapshot line: role, name (a JSON string), attributes with agent-browser's own words between them, value.
_LINE = re.compile(
    r'(?P<head>(?P<indent>\s*)- (?P<role>[A-Za-z][\w-]*))(?: (?P<name>"(?:\\.|[^"\\])*"))?'
    r"(?P<attributes>(?: \[[^\]]*\]| clickable| editable| focusable)*)(?P<shown>:(?P<value>\s.*)?)?")
_REF = re.compile(r"\bref=e\d+\b")
_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_TEXT_FIELDS = frozenset({"textbox", "searchbox", "combobox"})
_NUMBER_FIELDS = frozenset({"spinbutton", "slider"})
_DATE_FIELDS = frozenset({"Date", "DateTime", "InputTime"})
# These show a value nobody typed as text: a whole date, a file button's, a colour's, or how far something got.
_NOT_TYPED = _DATE_FIELDS | {"button", "ColorWell", "meter", "progressbar", "scrollbar", "separator"}
_NOTHING_SHOWN = frozenset({"(empty page)", "(no interactive elements)"})
VALUE_HIDDEN = "[value hidden]"
NAME_HIDDEN = "[name hidden]"
LINE_HIDDEN = "- [line hidden]"


def _key(text: str) -> str:
    """Text as names and values are compared: without spaces and invisible characters, which a name and a value
    print differently (a name joins runs of spaces and leaves out a no-break space)."""
    return "".join(char for char in text if not char.isspace() and unicodedata.category(char) not in {"Cc", "Cf"})


def _name(match: re.Match[str]) -> str | None:
    """The line's name as the page has it, or None when its quoting can't be read."""
    try:
        return json.loads(match["name"], strict=False) if match["name"] else ""
    except ValueError:
        return None


def _single(number: str) -> float:
    """A number at the precision a field's line prints it with: 19.99 comes back as 19.989999771118164."""
    return ctypes.c_float(float(number)).value


@dataclass
class _Typed:
    """What the fields of one snapshot hold, to find it again in the names of other elements."""

    texts: set[str] = field(default_factory=set)
    numbers: set[float] = field(default_factory=set)

    def learn(self, text: str) -> None:
        if key := _key(text):
            self.texts.add(key)

    def learn_value(self, role: str, value: str) -> None:
        if role in _NOT_TYPED or (role == "spinbutton" and value.strip() == "0"):
            return
        self.learn(value)
        if role in _NUMBER_FIELDS and _NUMBER.fullmatch(value.strip()):
            self.numbers.add(_single(value))

    def shown_in(self, name: str) -> bool:
        key = _key(name)
        return any(text in key for text in self.texts) or (
            bool(self.numbers) and any(_single(number) in self.numbers for number in _NUMBER.findall(name)))


def _kept_lines(snapshot: str, typed: _Typed) -> list[re.Match[str] | None]:
    """The lines to show, each parsed (None for one that can't be), learning what was typed on the way.

    Learned from: the value a field or an editable area shows, the text beneath one, and every line that isn't
    a snapshot line, because a value with line breaks runs on over the next lines as it was typed. A typed line
    can look like a snapshot line, so one that also appears whole as a text of the page counts as typed. Not
    learned from, because nobody typed it as text: a progress bar, a meter, the parts of a date or time and the
    text beneath a number ("mm" in an empty date would hide the name "Comments"), and a number field's 0, which
    an empty date part shows. Their values are hidden on their own lines all the same.
    """
    parsed = [(line, _LINE.fullmatch(line)) for line in snapshot.split("\n")]
    texts = {_key(_name(match) or "") for _, match in parsed if match and match["role"] == "StaticText"} - {""}
    kept: list[re.Match[str] | None] = []
    # Indents of the field, editable area and date the line is beneath, -1 for none. Lines beneath a field are dropped.
    field_role, field_indent, editable_indent, date_indent = "", -1, -1, -1
    for line, match in parsed:
        name = _name(match) if match else None
        if match is None or name is None or _key(line) in texts:
            typed.learn(line)
            if field_indent < 0 and line.strip():
                kept.append(None)
            continue
        role, indent, value = match["role"], len(match["indent"]), match["value"] or ""
        if 0 <= field_indent < indent:
            if role == "StaticText" and field_role in _TEXT_FIELDS:
                typed.learn(name)
            continue
        field_role, field_indent = (role, indent) if role in _TEXT_FIELDS | _NUMBER_FIELDS else ("", -1)
        editable_indent = editable_indent if editable_indent < indent else -1
        date_indent = date_indent if date_indent < indent else -1
        if role == "StaticText" and editable_indent >= 0:
            typed.learn(name)
        # Outside a field, only an editable area shows typed text, and not every one is marked contenteditable.
        if editable_indent < 0 and role not in _NOT_TYPED and (value or "contenteditable" in match["attributes"]):
            editable_indent = indent
        if role in _DATE_FIELDS:
            date_indent = indent
        elif date_indent < 0:
            typed.learn_value(role, value)
        kept.append(match)
    return kept


def _shown(match: re.Match[str], typed: _Typed) -> str:
    """One line with its value hidden, and its name when that repeats something typed; role and ref stay."""
    name = f" {match['name']}" if match["name"] else ""
    if name and typed.shown_in(_name(match) or ""):
        name = f" {NAME_HIDDEN}"
    line = f"{match['head']}{name}{match['attributes']}"
    if match["shown"] is None:
        return line
    return f"{line}{':' if _REF.search(match['attributes']) else ''} {VALUE_HIDDEN}"


def hide_field_values(snapshot: str) -> str:
    """Hide every value in a snapshot, drop the text beneath each field, and hide each name that repeats a value.

    A name can repeat a value because the browser builds some names from what is inside an element. A line that
    can't be parsed is hidden whole.
    """
    if snapshot.strip() in _NOTHING_SHOWN:
        return snapshot
    typed = _Typed()
    kept = _kept_lines(snapshot, typed)
    return "\n".join(LINE_HIDDEN if match is None else _shown(match, typed) for match in kept)


def hidden_snapshot(result: browser_cli.CommandResult) -> browser_cli.CommandResult | None:
    """A snapshot taken while a filled field shows: only `data.snapshot`, its values hidden; None for other output.

    Any other shape (a warning line before the JSON, an error, plain text) could carry a value, so it fails closed.
    """
    if result.timed_out or result.completion == "interrupted" or result.returncode != 0:
        return None
    data = browser_cli.json_object(result.stdout).get("data")
    snapshot = data.get("snapshot") if isinstance(data, dict) else None
    if not isinstance(snapshot, str):
        return None
    stdout = json.dumps({"success": True, "data": {"snapshot": hide_field_values(snapshot)}})
    return replace(result, stdout=stdout, stderr="")
