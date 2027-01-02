"""Blank every saved password out of what the browser returns to an agent (C6).

Every agent browser command's text comes back through ``tools.browser_runtime._run_owned``: its result,
and the text of any error it raised. That one place calls :func:`blank_output` once per command, which reads
the saved passwords once (``infra.saved_logins.blanking_values``) and replaces each form, raw, URL-encoded,
HTML-escaped or JSON-encoded, and with its whitespace as a snapshot or page text shows it, with :data:`BLANK`.
Short text forms match whole tokens; forms of at least eight characters also match inside words.
Number-shaped values match other digit groupings with digit boundaries.
That covers snapshots, page text, `get` results (get html too), eval and script results, console and network
logs, and error text.

A result that can't be checked, because the saved passwords couldn't be read, is withheld rather than returned
unchecked. Nothing here logs or returns a password: the values may remain in Python's regex cache.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Callable, Iterable
from urllib.parse import quote, quote_plus

from host_access.credential_terminal_codes import spans_with_codes
from infra import saved_logins
from infra.database import get_db

log = logging.getLogger(__name__)

BLANK = "[hidden]"
UNCHECKED = "Error: this browser result was withheld because it couldn't be checked for saved passwords."
# The characters each URL encoder leaves as they are: Python's quote with nothing safe, JavaScript's
# encodeURIComponent and encodeURI, the form encoder (URLSearchParams) and a path encoder that keeps "/".
# Python's quote never encodes letters, digits or "-_.~", so the browser's encoders are written out below.
_URL_SAFE = ("", "-_.!~*'()", "-_.!~*'();,/?:@&=+$#", "-_.*", "/")
# What the browser's own serialisers (the WHATWG URL standard) encode besides controls, DEL and non-ASCII:
# the query, the path with and without "^", which the standard added later, and the fragment (the part after
# "#"). Everything else stays as it is.
_QUERY, _PATH, _PATH_BEFORE_CARET, _FRAGMENT = ' "#<>\'', ' "#<>?`{}^', ' "#<>?`{}', ' "<>`'
_BROWSER_ENCODED = (_QUERY, _PATH, _PATH_BEFORE_CARET, _FRAGMENT)
# The form encoder (URLSearchParams and a submitted form) keeps only letters, digits and "*-._", so it writes
# "~" as %7E, and a space as "+".
_FORM_KEPT = frozenset("*-._")
_PERCENT = re.compile(r"%[0-9A-F]{2}")
# Page text's collapsible whitespace: a run of these shows as one space.
_COLLAPSIBLE = re.compile(r"[ \t\n\r\f]+")
_ASCII_SPACE = " \t\n\r\f"
_SNAPSHOT_LINE = re.compile(r'(?m)^[ \t]*- [\w-]+(?: "(?:\\.|[^"\\])*")?(?P<attrs>(?: \[[^\]\r\n]*\])+)(?=:[ \t]|$)')
_SNAPSHOT_REF = re.compile(r"\[ref=e\d+\]")


def _percent_encode(value: str, encoded: Callable[[str], bool]) -> str:
    return "".join("".join(f"%{byte:02X}" for byte in char.encode()) if encoded(char) else char for char in value)


def _serialiser(chars: str) -> Callable[[str], bool]:
    return lambda char: not " " < char < "\x7f" or char in chars


def _parsed(value: str, path: str | None) -> str:
    """The value written raw into a URL's path (encoded with `path`) or, when `path` is None, its query, as the
    browser's parser serialises it: "?" moves a path on to the query and "#" moves either on to the fragment.
    Each separator stays as it is, and each part is encoded with its own set."""
    sets = {"path": path or "", "query": _QUERY, "fragment": _FRAGMENT}
    part, out = ("path" if path is not None else "query"), []
    for char in value:
        if (char == "?" and part == "path") or (char == "#" and part != "fragment"):
            part = "query" if char == "?" else "fragment"
            out.append(char)
        else:
            out.append(_percent_encode(char, _serialiser(sets[part])))
    return "".join(out)


def _browser_url_forms(value: str) -> set[str]:
    forms = {_percent_encode(value, _serialiser(chars)) for chars in _BROWSER_ENCODED}
    forms |= {_parsed(value, path) for path in (_PATH, _PATH_BEFORE_CARET, None)}
    form = _percent_encode(value, lambda char: char != " " and not (
        char.isascii() and (char.isalnum() or char in _FORM_KEPT)))
    return forms | {form.replace(" ", "+")}


def _url_forms(value: str) -> set[str]:
    forms = {quote(value, safe=safe) for safe in _URL_SAFE} | {quote_plus(value, safe=safe) for safe in _URL_SAFE}
    forms |= _browser_url_forms(value)
    # Older encoders (RFC 2396 ones, Java's URLEncoder, Python before 3.7) also write "~" as %7E.
    return forms | {form.replace("~", "%7E") for form in forms}


def _literal(form: str) -> str:
    """The form as a regex, with each percent escape's hex digits matched in either case (%2f, %7e, %7E), since
    encoders differ and some mix cases."""
    return _PERCENT.sub(lambda match: "%" + "".join(f"[{char}{char.lower()}]" if char.isalpha() else char
                                                     for char in match.group(0)[1:]), re.escape(form))


def _json_forms(value: str) -> set[str]:
    """The value inside a JSON string, escaped once or twice, each time with non-ASCII escaped or kept, and "/"
    as "\\/"."""
    forms = set()
    for first in (True, False):
        once = json.dumps(value, ensure_ascii=first)[1:-1]
        forms |= {once, once.replace("/", "\\/")}
        for second in (True, False):
            forms.add(json.dumps(once, ensure_ascii=second)[1:-1])
    return forms


def _html_forms(value: str) -> set[str]:
    """The value as a browser serialises it into markup (Chrome 152, checked on a real page): text escapes &, <, >
    and U+00A0 as &nbsp;; an attribute also escapes " as &quot;. XMLSerializer keeps U+00A0 as it is, and
    attribute serialisation before Chrome escaped < and > there kept them, so both are written too."""
    escaped = value.replace("&", "&amp;")
    forms = set()
    for markup in (escaped.replace("<", "&lt;").replace(">", "&gt;"), escaped):
        for quoted in (markup, markup.replace('"', "&quot;")):
            forms |= {quoted, quoted.replace("\u00a0", "&nbsp;")}
    return forms


def _whitespace_forms(value: str) -> set[str]:
    """The value as a snapshot or page text shows it (Chrome 152, checked on a real page): a snapshot's page text
    drops U+00A0; page text collapses a run of spaces to one and trims spaces at either end; a snapshot line's
    end is trimmed of U+00A0 too. Any mix of these."""
    forms, todo = {value}, [value]
    while todo:
        text = todo.pop()
        for form in (text.replace("\u00a0", ""), _COLLAPSIBLE.sub(" ", text), text.strip(_ASCII_SPACE), text.strip()):
            if form not in forms:
                forms.add(form)
                todo.append(form)
    return forms


def encodings(value: str) -> set[str]:
    """Every written form of one saved value that is blanked: raw, URL-encoded, HTML-escaped, as a snapshot or
    page text shows its whitespace, and each of those JSON-encoded (get html and get text return theirs inside
    JSON). URLs and markup keep whitespace as written; only rendered text changes it. Derived forms without a
    letter or digit are omitted; the raw value is always retained."""
    whitespace = _whitespace_forms(value)
    plain = whitespace | {form for text in whitespace for form in _url_forms(text) | _html_forms(text)}
    return {form for text in plain for form in {text} | _json_forms(text)
            if form and (form == value or any(char.isalnum() for char in form))}


def _bounded(form: str, pattern: str) -> str:
    # Python's Unicode word characters except underscore are precisely letters and digits.
    return pattern + (r"(?![^\W_])" if form[-1].isalnum() else "")


def _digit_forms(digits: str) -> set[tuple[str, ...]]:
    transforms = (lambda char: char, lambda char: quote(char, safe=""),
                  lambda char: quote(char, safe="").lower(), lambda char: json.dumps(char)[1:-1],
                  lambda char: json.dumps(json.dumps(char)[1:-1])[1:-1])
    return {tuple(transform(char) for char in digits) for transform in transforms}


def _escaped_before(text: str, start: int) -> bool:
    if re.search(r"\\(?:[nrtbfv0]|x[0-9A-Fa-f]{2}|u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8})\Z", text[max(0, start - 10):start]):
        return True
    if start < 3 or not all(char in "0123456789abcdefABCDEF" for char in text[start - 2:start]):
        return False
    pos = start - 2
    while pos >= 2 and text[pos - 2:pos] == "25":
        pos -= 2
    return pos > 0 and text[pos - 1] == "%"


def _number_patterns(form: str) -> set[tuple[bool, tuple[int, str]]]:
    """Patterns for a number-shaped form in other digit groupings, each with whether it starts with a digit."""
    digits = "".join(char for char in form if char.isdigit())
    if not digits or not all(char.isdigit() or char in " -./" for char in form):
        return set()
    patterns = set()
    for encoded in _digit_forms(digits):
        pattern = r"(?: *|[-./]|\++|(?:%20)+|%2[fF]|\\{1,2}/)".join(map(re.escape, encoded))
        edge = encoded[0] + encoded[-1]
        suffix = r"(?!\d)" if edge[-1].isdigit() else ""
        patterns.add((edge[0].isdigit(), (len(digits), pattern + suffix)))
    return patterns


def _finder(values: Iterable[str]) -> Callable[[str], list[tuple[int, int]]]:
    """A search of a text for every written form of the values."""
    values = tuple(value for value in values if len(value) > 4)
    forms = {form for value in values for form in encodings(value)}
    patterns: dict[bool, set[tuple[int, str]]] = {True: set(), False: set()}
    numbers: dict[bool, set[tuple[int, str]]] = {True: set(), False: set()}
    for form in forms:
        if len(form) >= 8:
            patterns[False].add((len(form), _literal(form)))
        patterns[form[0].isalnum()].add((len(form), _bounded(form, _literal(form))))
        for bounded, pattern in _number_patterns(form):
            numbers[bounded].add(pattern)
    searches = []
    for entries, numeric in ((patterns, False), (numbers, True)):
        for bounded, candidates in entries.items():
            if candidates:
                alternatives = "|".join(pattern for _, pattern in sorted(candidates, reverse=True))
                searches.append((re.compile(rf"(?:{alternatives})"), bounded, numeric))

    def find(text: str) -> list[tuple[int, int]]:
        spans = []
        for compiled, bounded, numeric in searches:
            position = 0
            while match := compiled.search(text, position):
                start, end = match.span()
                previous = text[start - 1] if start else ""
                blocked = previous.isdecimal() if numeric else previous.isalnum()
                if not bounded or not blocked or _escaped_before(text, start):
                    spans.append((start, end))
                position = start + 1
        return spans

    return find


def blank(text: str, values: Iterable[str], *, snapshot: bool = False) -> str:
    """Hide saved forms, also as a terminal shows them, retaining structural references in parsed snapshot lines."""
    find = _finder(values)
    spans = find(text) + (spans_with_codes(text, find) or [])
    if snapshot and spans:
        refs = [(line.start("attrs") + ref.start(), line.start("attrs") + ref.end())
                for line in _SNAPSHOT_LINE.finditer(text)
                for ref in _SNAPSHOT_REF.finditer(line.group("attrs"))]
        for left, right in refs:
            remaining = []
            for start, end in spans:
                if end <= left or start >= right:
                    remaining.append((start, end))
                else:
                    if start < left:
                        remaining.append((start, left))
                    if end > right:
                        remaining.append((right, end))
            spans = remaining
    if not spans:
        return text
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    parts: list[str] = []
    end = 0
    for start, stop in merged:
        parts.extend((text[end:start], BLANK))
        end = stop
    return "".join(parts) + text[end:]


def saved_values() -> frozenset[str]:
    """The one reader of every saved value to blank; raises when they can't be read."""
    db = get_db()
    try:
        return saved_logins.blanking_values(db=db)
    finally:
        db.close()


def shows_saved_value(text: str) -> bool:
    """Whether any saved value shows in the text in a form :func:`blank` hides. Raises when they can't be read."""
    values = saved_values()
    return bool(values) and blank(text, values) != text


def blank_output(text: str, *, snapshot: bool = False) -> str:
    """One command's text with every saved password blanked; withheld when the saved passwords can't be read."""
    try:
        values = saved_values()
    except Exception:  # noqa: BLE001 - any failure withholds the result; the text is fixed
        log.warning("browser output withheld: saved passwords couldn't be read for blanking")
        return UNCHECKED
    return blank(text, values, snapshot=snapshot) if values else text
