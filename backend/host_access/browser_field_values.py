"""Hide what was typed into a snapshot's fields; browser_control decides when a snapshot needs it."""
from __future__ import annotations

import ctypes
import json
import re
import unicodedata
from collections import Counter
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
_NO_PLACE = 1 << 30  # the indent of a line that shows none: deeper than every other, so nothing counts as beneath it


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


def _numbers(text: str) -> set[float]:
    """Each number in a text. A page writes a field's number in the browser's language, 19,99 or \u0661\u0669\u066b\u0669\u0669, but without
    a mark between thousands, so the text is also read with a comma as the decimal mark."""
    readings = {text, text.replace("\u066b", ".").replace(",", ".")}
    return {_single(number) for reading in readings for number in _NUMBER.findall(reading)}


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
            bool(self.numbers) and not self.numbers.isdisjoint(_numbers(name)))


def _listed_ref(match: re.Match[str] | None, refs: dict[str, Any]) -> str:
    """The ref this line names, if agent-browser lists that ref with the line's role and name, else "".

    It lists a blank name for an element whose printed name it took from the element's text.
    """
    ref = _REF.search(match["attributes"]) if match else None
    listed = refs.get(ref[1]) if ref else None
    name = _name(match) if match else None
    if not (match and ref) or name is None or not isinstance(listed, dict) or listed.get("role") != match["role"]:
        return ""
    return ref[1] if not listed.get("name") or _key(str(listed["name"])) == _key(name) else ""


def _kind(match: re.Match[str] | None) -> str:
    """What a line means for the lines beneath it: "text", "number", "date", "editable", "unread", or "" for nothing."""
    if match is None:
        return "unread"
    role = match["role"]
    if role in _TEXT_FIELDS:
        return "text"
    if role in _NUMBER_FIELDS:
        return "number"
    if role in _DATE_FIELDS:
        return "date"
    # Outside a field, only an editable area shows typed text, and not every one is marked contenteditable.
    shows_text = role not in _NOT_TYPED and (match["value"] or "contenteditable" in match["attributes"])
    return "editable" if shows_text else ""


def _runs_on(match: re.Match[str]) -> bool:
    """Whether this line's value can go on over the next lines."""
    return match["value"] is not None and _kind(match) in {"text", "editable"}


class _Reader:
    """Tells the page's own lines in one snapshot from the lines of a value.

    A value with line breaks runs on over the next lines as it was typed, so a typed line can look like any snapshot
    line. An element agent-browser lists in `refs` is told by its ref, role and name. When two lines claim one ref, one
    of them may be typed, so both are shown with only the role and ref the list gives. An interactive-only snapshot
    (-i) prints nothing but listed elements. A full one also prints lines without a ref: after a value they start again
    with the first line beneath the field, two spaces deeper than the field, or with the next listed element if nothing
    is beneath it.
    """

    def __init__(self, snapshot: str, refs: dict[str, Any], interactive: bool) -> None:
        self.refs, self.interactive = refs, interactive
        self.parsed = [(line, _LINE.fullmatch(line)) for line in snapshot.split("\n")]
        self.claims = Counter(_listed_ref(match, refs) for _, match in self.parsed)
        named = [(match["role"], _key(_name(match) or "")) for _, match in self.parsed if match]
        self.texts = {name for role, name in named if role == "StaticText"} | {""}
        self.all_names = "".join(name for _, name in named)

    def _typed(self, line: str, match: re.Match[str] | None, value_indent: int | None) -> bool:
        """Whether a line that is no listed element was typed; `value_indent` is that of a value still running on."""
        if self.interactive or _key(line) in self.texts:
            return True
        if value_indent is None:
            return False
        # An editor that keeps spaces can hold a line as deep as the first one beneath it, but its text shows there too.
        return match is None or len(match["indent"]) != value_indent + 2 or _key(line) in self.all_names

    def lines(self, typed: _Typed) -> list[tuple[int, re.Match[str] | None]]:
        """The page's own lines, each with its indent and its parts (None if it can't be read); learns the others."""
        own: list[tuple[int, re.Match[str] | None]] = []
        value_indent: int | None = None
        for line, match in self.parsed:
            ref = _listed_ref(match, self.refs)
            if match and ref and self.claims[ref] > 1:
                typed.learn(line)
                typed.learn(_name(match) or "")
                typed.learn_value(match["role"], match["value"] or "")
                own.append((len(match["indent"]), _LINE.fullmatch(f"{match['head']} [ref={ref}]")))
                if value_indent is None and _runs_on(match):
                    value_indent = len(match["indent"])
                continue
            if not ref and self._typed(line, match, value_indent):
                typed.learn(line)
                if match and match["role"] == "StaticText":  # after a field with nothing beneath it, this may be another's
                    typed.learn(_name(match) or "")
                if self.interactive and _REF.search(line):  # it may be an element whose line can't be read
                    own.append((_NO_PLACE, None))
                continue
            if not match or _name(match) is None or (not ref and _REF.search(match["attributes"])):
                typed.learn(line)
                start = _LINE_START.match(line)
                own.append((len(start["indent"]) if start else _NO_PLACE, None))
                continue
            value_indent = len(match["indent"]) if _runs_on(match) else None
            own.append((len(match["indent"]), match))
        return own


def _kept_lines(own: list[tuple[int, re.Match[str] | None]], typed: _Typed, claims: Counter[str]) -> list[re.Match[str] | None]:
    """The lines of a full snapshot to show (None for one that can't be read), learning what the fields hold.

    Learned from: the value a field or an editable area shows and the text beneath one. Not learned from, because
    nobody typed it as text: a progress bar, a meter, the parts of a date or time and the text beneath a number ("mm"
    in an empty date would hide the name "Comments"), and a number field's 0, which an empty date part shows. Their
    values are hidden on their own lines all the same. Beneath a field, only listed elements are shown. A line that
    can't be read may be a field, so it is treated as one. A line whose ref another line claims too may be a typed
    copy in a field or the field itself, so the text beneath it is learned.
    """
    kept: list[re.Match[str] | None] = []
    beneath: dict[str, int] = {}  # the kinds of line this one is beneath, each with its indent
    for indent, match in own:
        beneath = {kind: above for kind, above in beneath.items() if above < indent}
        if match and match["role"] == "StaticText" and beneath.keys() & {"text", "editable", "unread"}:
            typed.learn(_name(match) or "")
        if match and "date" not in beneath:
            typed.learn_value(match["role"], match["value"] or "")
        ref = _REF.search(match["attributes"]) if match else None
        if ref or not beneath.keys() & {"text", "number", "unread"}:
            kept.append(match)
        beneath.setdefault(_kind(match), indent)
        if ref and claims[ref[1]] > 1:
            beneath.setdefault("editable", indent)
    return kept


def _kept_controls(own: list[tuple[int, re.Match[str] | None]], typed: _Typed) -> list[re.Match[str] | None]:
    """The lines of an interactive-only snapshot (-i) to show: all of them, learning each value.

    The parts of a date or time stand here as number fields, no different from the boxes of a code, so they are
    learned: a filled date hides more names than in a full snapshot.
    """
    for _, match in own:
        if match:
            typed.learn_value(match["role"], match["value"] or "")
    return [match for _, match in own]


def _shown(match: re.Match[str], typed: _Typed) -> str:
    """One line with its value hidden, and its name when that repeats something typed; role and ref stay."""
    name = f" {match['name']}" if match["name"] else ""
    if name and typed.shown_in(_name(match) or ""):
        name = f" {NAME_HIDDEN}"
    line = f"{match['head']}{name}{match['attributes']}"
    if match["shown"] is None:
        return line
    return f"{line}{':' if _REF.search(match['attributes']) else ''} {VALUE_HIDDEN}"


def hide_field_values(snapshot: str, refs: dict[str, Any], *, interactive: bool) -> str:
    """Hide every value in a snapshot, drop the text beneath each field, and hide each name that repeats a value.

    `refs` is agent-browser's list of the elements it printed with a ref; `interactive` says the snapshot is an
    interactive-only one (-i). A name can repeat a value because the browser builds some names from what is inside an
    element. Run it off the event loop: a page decides how long its snapshot is, and the time grows with it.
    """
    if snapshot.strip() in _NOTHING_SHOWN:
        return snapshot
    typed = _Typed()
    reader = _Reader(snapshot, refs, interactive)
    own = reader.lines(typed)
    kept = _kept_controls(own, typed) if interactive else _kept_lines(own, typed, reader.claims)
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
    refs = data.get("refs") if isinstance(data, dict) else None
    if not isinstance(snapshot, str) or not isinstance(refs, dict):
        return None
    stdout = json.dumps({"success": True, "data": {"snapshot": hide_field_values(snapshot, refs, interactive=interactive)}})
    return replace(result, stdout=stdout, stderr="")
