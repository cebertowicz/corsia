"""Patterns for a credential name and the whole value given to it.

A value is hidden whole however its string is written: with a prefix, in triple
quotes or a template string, over several lines, with an escaped quote inside,
or as JSON held in another JSON string. ``credential_sanitizer`` applies these.
"""

from __future__ import annotations

from collections.abc import Iterator
import re


CREDENTIAL_KEY = (
    r"(?:pgpassword|"
    r"(?:[A-Za-z0-9]+[-_])*(?:"
    r"api[-_]?key|token|secret|password|passwd|credentials?|"
    r"private[-_]?key|secret[-_]access[-_]key))"
)
# Text that is itself in a JSON string has its quotes escaped: \" one string deep, \\\" two, and
# seven backslashes three deep. A quote inside the value stands one level deeper than the value's own.
_ESCAPE = r"\\{0,7}"
_STRING_PREFIX = r"(?:(?:[rubft]{1,3}|\$)(?=\\*[\"'])|String\.raw(?=`))?"
_OPENING = rf"{_STRING_PREFIX}{_ESCAPE}[\"'`]"


def _to_closing(escape: str, quote: str, inside: str, any_character: str) -> str:
    """The rest of a string after its opening quote, as group ``inside``, and its closing quote.

    With k backslashes before the opening quote, a quote closes the string when k more than a
    multiple of 2k + 2 stand before it. When none does, the first quote of the same form closes it.
    """
    pairs = rf"(?:(?P={escape})(?P={escape})\\\\)*"
    return (
        rf"(?P<{inside}>{any_character}*?(?<!\\)(?={pairs}(?P={quote}))"
        rf"|{any_character}*?(?=(?P={quote}))){pairs}(?P={quote})"
    )


_ONE_LINE = (
    rf"(?P<quote>(?P<escape>{_ESCAPE})[\"'])(?!(?P=quote){{2}})" + _to_closing("escape", "quote", "quoted", ".")
    # 'it''s': YAML and SQL write a quote inside a string as two. One left open hides its line.
    + r"(?:(?<=[^\"'][\"'])(?P=quote)(?:.*?(?P=quote)|[^\r\n]*))*"
)
_LONG_OPENING = rf"(?P<long>(?P<deep>{_ESCAPE})(?:(?P<mark>[\"'])(?:(?P=deep)(?P=mark)){{2}}|`))"
# In a shell, 'abc'def is one value.
_GLUED = r"(?:[\w$][^\s,;&}\])\"'`\\]*)?"
_STRING = (
    rf"(?P<string_prefix>{_STRING_PREFIX})(?:"
    + _LONG_OPENING + _to_closing("deep", "long", "long_text", r"[\s\S]") + rf"|{_ONE_LINE}){_GLUED}"
)
# A long string whose end isn't in the text, such as one line of a search result.
_CUT_STRING = rf"{_STRING_PREFIX}{_ESCAPE}(?:\"\\*\"\\*\"|'\\*'\\*'|`)[^\r\n]*"
_YAML_BLOCK = (
    r"[|>][0-9+-]{0,2}[ \t]*(?:#[^\r\n]*)?(?:\r?\n[ \t]*)*\r?\n(?P<indent>[ \t]+)[^\s][^\r\n]*"
    r"(?:(?:\r?\n[ \t]*)*\r?\n(?P=indent)[^\r\n]*)*"
)
# ``("...", "...")``: a list, a pair, or one long string written over several lines.
_BRACKET = r"[(\[](?:[\s,]|\\{1,7}[nrt])*"
_BRACKETED = (
    rf"(?={_BRACKET}{_OPENING})[(\[](?:(?:[\s,]|\\{{1,7}}[nrt])*{_STRING_PREFIX}"
    rf"(?:(?P<heavy>\"\"\"|'''|`)(?:[\s\S]*?(?P=heavy)|[^\r\n]*)"
    rf"|(?P<held>(?P<held_escape>{_ESCAPE})[\"'])" + _to_closing("held_escape", "held", "held_text", ".") + "))+"
    r"(?:(?<=[^\"'][\"'])[\"'][^\r\n]*)?"
)
_BARE = r"[^\s,;&}\]]+"
# What may stand before a value is hidden with it, since it may be the value itself: the type in
# ``name: str = "..."``, and YAML's ``&anchor`` and ``!tag``.
_TYPE_NAME = r"&?[A-Za-z_][\w.]*(?:[\[<][^\]>\n]*[\]>])*[?]?"
_TYPE = rf"{_TYPE_NAME}(?:[ \t]*\|[ \t]*{_TYPE_NAME})*(?=[ \t]*=[ \t]*{_OPENING})"
_YAML_MARKS = r"[&!][^\s,\[\]{}]*(?:[ \t]+[&!][^\s,\[\]{}]*)*(?=[ \t]+[^\s,;&}\]])"
_BEFORE = rf"(?:(?P<before>{_TYPE}|{_YAML_MARKS})[ \t]*=?[ \t]*)?"
_VALUE = rf"{_BEFORE}(?:{_STRING}|(?P<bare>{_CUT_STRING}|{_YAML_BLOCK}|{_BRACKETED}|{_BARE}))"

# ``=>`` leads to a value only when a string follows, and ``==`` only when that string holds a digit, or the
# marker of a value hidden before: code compares names with each other and with plain words and flags.
_EQUALS = rf"(?:[:?+]=|={{2,3}}(?=\s*{_OPENING}[^\"'`\r\n]*[0-9\[])|=>(?=\s*{_OPENING})|=)"
_ASSIGNS = rf"\s*(?:{_EQUALS}|:)\s*"

ASSIGNMENT_LABEL_RE = re.compile(
    rf"(?P<prefix>(?:(?P<key_quote>{_ESCAPE}[\"'])(?:{CREDENTIAL_KEY}|(?:set-)?cookie)(?P=key_quote)"
    rf"|(?<![A-Za-z0-9_-]){CREDENTIAL_KEY}){_ASSIGNS})",
    re.IGNORECASE,
)
ASSIGNMENT_RE = re.compile(ASSIGNMENT_LABEL_RE.pattern + _VALUE, re.IGNORECASE)
COOKIE_LABEL_RE = re.compile(rf"(?P<prefix>(?<![A-Za-z0-9_-])(?:set-)?cookie\s*{_EQUALS}\s*)", re.IGNORECASE)
COOKIE_ASSIGNMENT_RE = re.compile(COOKIE_LABEL_RE.pattern + _VALUE, re.IGNORECASE)
# A header's whole string. Unquoted, the words after the name are a sentence as often as a value.
AUTH_LABEL_RE = re.compile(
    rf"(?P<prefix>(?:(?P<key_quote>{_ESCAPE}[\"'])(?:proxy-)?authorization(?P=key_quote){_ASSIGNS}"
    rf"|(?<![A-Za-z0-9_-])authorization\s*{_EQUALS}\s*))(?={_OPENING})",
    re.IGNORECASE,
)
AUTH_ASSIGNMENT_RE = re.compile(AUTH_LABEL_RE.pattern + _STRING, re.IGNORECASE)
AUTH_VALUE_RE = re.compile(r"(?P<scheme>bearer|basic|token)(?:\s+(?P<value>[\s\S]*))?", re.IGNORECASE)

_OPENING_RE = re.compile(rf"(?:{_BRACKET})?{_OPENING}", re.IGNORECASE)
_LINE_BREAK_RE = re.compile(r"\r\n|\n|\r")
# The label alone, for the rules whose value can run on over further labels.
_LABEL_RES = {
    ASSIGNMENT_RE: ASSIGNMENT_LABEL_RE, COOKIE_ASSIGNMENT_RE: COOKIE_LABEL_RE, AUTH_ASSIGNMENT_RE: AUTH_LABEL_RE,
}
_BARE_RES = {
    pattern: re.compile(rf"{_LABEL_RES[pattern].pattern}(?P<bare>{_BARE})", re.IGNORECASE)
    for pattern in (ASSIGNMENT_RE, COOKIE_ASSIGNMENT_RE)
}


def line_breaks(text: str) -> str:
    """The text's own line breaks: hiding a value over several lines keeps the line count."""
    return "".join(_LINE_BREAK_RE.findall(text))


def labelled_values(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    """Each label with its value, in order, also a label that stands inside the value before it."""
    label_re = _LABEL_RES.get(pattern)
    at = bare_end = counted = marks = 0
    while label := (label_re or pattern).search(text, at):
        at = label.end("prefix")
        if at < bare_end and not (label_re and _OPENING_RE.match(text, at)):
            continue  # Its value ends where the one it stands in ends, which is hidden already.
        match = pattern.match(text, label.start())
        if match and label_re and match.group("long") == "`":
            line = text.rfind("\n", counted, label.start())
            marks = text.count("`", max(line, counted), label.start()) + (marks if line < 0 else 0)
            counted = label.start()
            if marks % 2:  # The label stands in inline code, which this backtick closes.
                if at < bare_end or pattern not in _BARE_RES:
                    continue
                match = _BARE_RES[pattern].match(text, label.start())
        if match is None:
            continue
        if not label_re or match.groupdict().get("bare") is not None:
            bare_end = match.end()
        yield match
