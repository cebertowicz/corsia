"""Hide what was typed into a snapshot's fields; browser_control decides when a snapshot needs it."""
from __future__ import annotations

import ctypes
import json
import re
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Any

from host_access import browser_cli

# One snapshot line: role, name (a JSON string), attributes with agent-browser's own words between them, value.
_LINE = re.compile(
    r'(?P<head>(?P<indent>\s*)- (?P<role>[A-Za-z][\w-]*))(?: (?P<name>"(?:\\.|[^"\\])*"))?'
    r"(?P<attributes>(?: \[[^\]]*\]| clickable| editable| focusable)*)(?P<shown>:(?P<value>\s.*)?)?")
_LINE_START = re.compile(r"(?P<indent>\s*)- [A-Za-z]")
_REF = re.compile(r"\bref=(e\d+)\b")
# Each number in a text, read from every place one can start: "No.19.99" holds .19 and 19.99. A minus sign is left out,
# because in "ID-19.99" it is a dash.
_NUMBER = re.compile(r"(?<!\d)(?=((?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?))")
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
    text = "".join(text.split())
    return text if text.isprintable() else "".join(char for char in text if unicodedata.category(char) not in {"Cc", "Cf"})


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
        number = value.strip().lstrip("+-")
        if role in _NUMBER_FIELDS and (match := _NUMBER.match(number)) and match[1] == number:
            self.numbers.add(_single(number))

    def keep_texts_in(self, names: list[str]) -> None:
        """Drop the texts no name repeats, each looked up once in all the names, so few are left to compare by name."""
        joined = "\n".join(map(_key, names))  # a key has no line break, so no text is found across two names
        self.texts = {text for text in self.texts if text in joined}

    def shown_in(self, name: str) -> bool:
        key = _key(name)
        return any(text in key for text in self.texts) or (
            bool(self.numbers) and any(_single(number) in self.numbers for number in _NUMBER.findall(name)))


def _read_lines(snapshot: str) -> list[tuple[str, int, re.Match[str] | None]]:
    """Each line of a full snapshot with its indent, or -1 for a line that was typed, and its parts if it can be read.

    A value with line breaks runs on over the next lines as it was typed. A typed line can look like a snapshot
    line, but it also stands whole as a text beneath its field.
    """
    parsed = [(line, _LINE.fullmatch(line)) for line in snapshot.split("\n")]
    texts = {_key(_name(match) or "") for _, match in parsed if match and match["role"] == "StaticText"} - {""}
    lines = []
    for line, match in parsed:
        start = None if _key(line) in texts else _LINE_START.match(line)
        readable = start and match and _name(match) is not None
        lines.append((line, len(start["indent"]) if start else -1, match if readable else None))
    return lines


def _kept_lines(snapshot: str, typed: _Typed) -> list[re.Match[str] | None]:
    """The lines of a full snapshot to show, each parsed (None for one that can't be), learning what was typed.

    Learned from: the value a field or an editable area shows, the text beneath one, and every typed line. Not
    learned from, because nobody typed it as text: a progress bar, a meter, the parts of a date or time and the
    text beneath a number ("mm" in an empty date would hide the name "Comments"), and a number field's 0, which
    an empty date part shows. Their values are hidden on their own lines all the same. A line that starts like a
    snapshot line but can't be read may be a field, so the text beneath it is learned and the lines there are dropped.
    """
    kept: list[re.Match[str] | None] = []
    # Indents of the field, editable area, date and unread line this line is beneath, -1 for none.
    # Lines beneath a field or an unread line are dropped.
    field_role, field_indent, editable_indent, date_indent, unread_indent = "", -1, -1, -1, -1
    for line, indent, match in _read_lines(snapshot):
        if match is None:
            typed.learn(line)
        if indent < 0:  # typed
            if field_indent < 0 and unread_indent < 0 and line.strip():
                kept.append(None)
            continue
        if 0 <= field_indent < indent:
            if match and match["role"] == "StaticText" and field_role in _TEXT_FIELDS:
                typed.learn(_name(match) or "")
            continue
        field_role, field_indent = "", -1
        editable_indent, date_indent, unread_indent = (
            above if above < indent else -1 for above in (editable_indent, date_indent, unread_indent))
        if match is None:
            if unread_indent < 0:
                kept.append(None)
                unread_indent = indent
            continue
        role, value = match["role"], match["value"] or ""
        if role in _TEXT_FIELDS | _NUMBER_FIELDS:
            field_role, field_indent = role, indent
        if role == "StaticText" and max(editable_indent, unread_indent) >= 0:
            typed.learn(_name(match) or "")
        # Outside a field, only an editable area shows typed text, and not every one is marked contenteditable.
        if editable_indent < 0 and role not in _NOT_TYPED and (value or "contenteditable" in match["attributes"]):
            editable_indent = indent
        if role in _DATE_FIELDS:
            date_indent = indent
        elif date_indent < 0:
            typed.learn_value(role, value)
        if unread_indent < 0:
            kept.append(match)
    return kept


def _is_control(match: re.Match[str], refs: dict[str, Any]) -> bool:
    """Whether agent-browser lists this line's ref with the same role and name.

    It lists a blank name for an element whose printed name it took from the element's text.
    """
    ref, name = _REF.search(match["attributes"]), _name(match)
    listed = refs.get(ref[1]) if ref else None
    if name is None or not isinstance(listed, dict) or listed.get("role") != match["role"]:
        return False
    return not listed.get("name") or _key(str(listed["name"])) == _key(name)


def _kept_controls(snapshot: str, refs: dict[str, Any], typed: _Typed) -> list[re.Match[str] | None]:
    """The lines of an interactive-only snapshot (-i) to show, learning what was typed on the way.

    This form prints only elements with a ref, and no text beneath a field. So a line that isn't an element listed
    in `refs` was typed, whatever it looks like: it is learned and dropped. One that names a ref leaves a hidden
    line, because it may be an element whose line can't be read. The parts of a date or time stand here as number
    fields, no different from the boxes of a code, so they are learned: a filled date hides more names than in a
    full snapshot.
    """
    kept: list[re.Match[str] | None] = []
    for line in snapshot.split("\n"):
        match = _LINE.fullmatch(line)
        if match and _is_control(match, refs):
            typed.learn_value(match["role"], match["value"] or "")
            kept.append(match)
            continue
        typed.learn(line)
        if _REF.search(line):
            kept.append(None)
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


def hide_field_values(snapshot: str, refs: dict[str, Any] | None = None) -> str:
    """Hide every value in a snapshot, drop the text beneath each field, and hide each name that repeats a value.

    `refs` is agent-browser's list of the elements in an interactive-only snapshot (-i), None for a full one. A name
    can repeat a value because the browser builds some names from what is inside an element. A line that can't be
    parsed is hidden whole, in a full snapshot with the lines beneath it. Run it off the event loop: a page decides
    how long its snapshot is, and the time grows with it.
    """
    if snapshot.strip() in _NOTHING_SHOWN:
        return snapshot
    typed = _Typed()
    kept = _kept_lines(snapshot, typed) if refs is None else _kept_controls(snapshot, refs, typed)
    typed.keep_texts_in([_name(match) or "" for match in kept if match])
    return "\n".join(LINE_HIDDEN if match is None else _shown(match, typed) for match in kept)


def hidden_snapshot(result: browser_cli.CommandResult, *, interactive: bool) -> browser_cli.CommandResult | None:
    """A snapshot taken while a filled field shows: only `data.snapshot`, its values hidden; None for other output.

    Any other shape (a warning line before the JSON, an error, plain text) could carry a value, so it fails closed.
    """
    if result.timed_out or result.completion == "interrupted" or result.returncode != 0:
        return None
    data = browser_cli.json_object(result.stdout).get("data")
    snapshot = data.get("snapshot") if isinstance(data, dict) else None
    refs = data.get("refs") if isinstance(data, dict) and interactive else None
    if not isinstance(snapshot, str) or (interactive and not isinstance(refs, dict)):
        return None
    stdout = json.dumps({"success": True, "data": {"snapshot": hide_field_values(snapshot, refs)}})
    return replace(result, stdout=stdout, stderr="")
