"""The patterns ``credential_value_forms`` puts together: labels, and the parts of a value."""

from __future__ import annotations

import re


CREDENTIAL_KEY = (
    r"(?:pgpassword|"
    r"(?:[A-Za-z0-9]+[-_])*(?:"
    r"api[-_]?key|token|secret|password|passwd|credentials?|"
    r"private[-_]?key|secret[-_]access[-_]key))"
)
# Where a name or a key may start. In a JSON string the letter of an escaped line break or tab touches what follows.
# A capital letter there is no escape.
_AFTER_BREAK = r"(?-i:(?<=\\[nrt]))"
WORD_START = rf"(?:\b|{_AFTER_BREAK})"
NAME_START = rf"(?:(?<![A-Za-z0-9_-])|{_AFTER_BREAK})"
_BREAK_BEFORE_RE = re.compile(r"(?<!\\)(\\{1,7})[nrt]\Z")

# A string held directly in another ends just before it: the outer quotes stand right after its own.
_OUTER_CLOSINGS = r"(?:\\{0,6}[\"'`]){0,7}+"


def _end_in_string(depth: int) -> re.Pattern[str]:
    """What ends an unquoted value in a string whose breaks have ``depth`` backslashes: a break, or the string's end.

    Fewer backslashes stand before the string's closing quote. Pairs before either are the value's own last
    backslashes. An apostrophe may be the value's own too, so it counts only where the value ends anyway.
    """
    closing = rf"(?P<closing>\"(?=\\|{_OUTER_CLOSINGS}(?:[\s,;:)}}\]]|\Z))|'(?=[\s,;}}\]]|\Z))"
    return re.compile(rf"(?<!\\)(?:\\{{{2 * depth}}})*+(?:(?P<break>\\{{{depth}}}[nrt])|\\{{0,{depth - 1}}}{closing})")


_ENDS_IN_STRING = tuple(_end_in_string(depth) for depth in range(1, 8))


def end_after_break(text: str, name: int) -> re.Pattern[str] | None:
    """When the bare name at ``name`` touches an escaped break: what ends an unquoted value of the name there."""
    found = _BREAK_BEFORE_RE.search(text, max(0, name - 9), name) if text[name].isalnum() else None
    return _ENDS_IN_STRING[len(found.group(1)) - 1] if found else None


SPACE_RE = re.compile(r"\s++")


def past_breaks(in_string: re.Pattern[str], text: str, at: int, end: int) -> int:
    """Past the breaks and spaces before a value. Backslashes that stand before a break are the value itself."""
    while ((gap := in_string.match(text, at, end)) and gap.start("break") == at) or (gap := SPACE_RE.match(text, at, end)):
        at = gap.end()
    return at


# Text that is itself in a JSON string has its quotes escaped: \" one string deep, \\\" two, and
# seven backslashes three deep. A quote inside the value stands one level deeper than the value's own.
_ESCAPE = r"\\{0,7}"
_STRING_PREFIX = r"(?:(?:[rubft]{1,3}|\$)(?=\\*[\"'])|String\.raw(?=`))?"
_OPENING = rf"{_STRING_PREFIX}{_ESCAPE}[\"'`]"


def _to_closing(escape: str, quote: str, any_character: str) -> str:
    """The rest of a string after its opening quote, and its closing quote.

    With k backslashes before the opening quote, a quote closes the string when k more than a
    multiple of 2k + 2 stand before it. When none does, the first quote of the same form closes it.
    """
    pairs = rf"(?:(?P={escape})(?P={escape})\\\\)*"
    return (
        rf"(?:{any_character}*?(?<!\\)(?={pairs}(?P={quote}))"
        rf"|{any_character}*?(?=(?P={quote}))){pairs}(?P={quote})"
    )


STRING_RE = re.compile(
    rf"{_STRING_PREFIX}(?:"
    rf"(?P<long>(?P<deep>{_ESCAPE})(?P<mark>[\"'])(?:(?P=deep)(?P=mark)){{2}})" + _to_closing("deep", "long", r"[\s\S]")
    + rf"|(?P<quote>(?P<escape>{_ESCAPE})[\"'])(?!(?P=quote){{2}})" + _to_closing("escape", "quote", ".") + ")",
    re.IGNORECASE,
)
OPENING_RE = re.compile(_OPENING, re.IGNORECASE)
HOLDER_RE = re.compile(r"(?<![\\\"'`])\\{0,7}[\"'`]\Z")
LONG_OPENING_RE = re.compile(rf"{_STRING_PREFIX}{_ESCAPE}(?:\"\\*\"\\*\"|'\\*'\\*'|(?P<template>`))", re.IGNORECASE)
_GAP = r"(?:\s|\\{1,7}[nrt])*+"
JOINED_RE = re.compile(rf"{_GAP}\+{_GAP}(?={_OPENING})", re.IGNORECASE)
# After the closing quote of a string that holds a value: what JSON or code writes next, or the line's end.
STRING_CLOSED_RE = re.compile(rf"{_OUTER_CLOSINGS}(?:{_GAP}(?:[,;:)}}\]]|\Z)|[ \t]*[\r\n])")
# By what ends an unquoted value in a string: the string's own closing quote. Quotes in the string have more backslashes.
CLOSING_QUOTE = {
    in_string: re.compile(rf"(?<!\\)(?:\\{{{2 * depth}}})*+\\{{0,{depth - 1}}}\"")
    for depth, in_string in enumerate(_ENDS_IN_STRING, 1)
}


def quote_form(quote: str, depth: int) -> int:
    """One bit for a quote with ``depth`` backslashes before it."""
    return 1 << "\"'`".index(quote) * 8 + min(depth, 7)


# What closes a JSON string, by the backslashes before the quote that opened it, and what JSON writes after that: the
# closing quotes of the strings around it, which have fewer, then a bracket, or a comma or colon and a whole next value.
_JSON_NEXT = (
    rf"{_GAP}(?:\Z|[}}\]](?=[\s,}}\]\"\\]|\Z)|[,:]{_GAP}(?:[\[{{](?={_GAP}[\[{{\]}}\"\\\d-])"
    rf"|(?:(?P<next>\\{{0,7}})\"(?:(?!(?<!\\)(?P=next)\")[^\r\n])*+(?P=next)\"|-?\d[\d.eE+-]*+|true|false|null)"
    rf"(?={_GAP}[,:}}\]])))"
)
JSON_ENDS = tuple(
    (
        re.compile(rf"(?<!\\)(?:\\{{{2 * depth + 2}}})*+\\{{{depth}}}\""),
        re.compile((rf"(?:\\{{0,{depth - 1}}}\")*+" if depth else "") + _JSON_NEXT),
    )
    for depth in range(8)
)
_JSON_BEFORE_RE = re.compile(rf"(?:\A|[\[{{,:]){_GAP}\Z")


def _opens_json_string(text: str, at: int) -> bool:
    """Whether the quote at ``at``, its backslashes included, stands where JSON opens a string. In prose or a shell it may not."""
    if text[at] == "\\" and text[at - 1:at] == '"':  # A string held directly in another.
        return True
    return _JSON_BEFORE_RE.search(text[max(0, at - 40):at]) is not None


# In a shell, 'abc'def and 'it'\''s' are one value.
GLUED_RE = re.compile(r"[\w$][^\s,;&}\])\"'`\\]*|\\{1,8}'(?=')")


def _nested_glued(depth: int) -> re.Pattern[str]:
    """What follows a string with no space, where ``depth`` backslashes stand before the string's quotes.

    In a JSON string all of it is part of the value: name=\\"abc\\"-def, and the call in
    name=\\"abc\\"+f(k=1)+\\"def\\". The end of a tag isn't, nor a : or ) that ends the line or stands before a space.
    A backslash of the text itself is written as depth + 1 of them. An odd number of those makes the quote after
    them a character of the value; after an even number the quote opens the next string.
    """
    quote, pairs = rf"(?:\\{{{depth}}}\"|['`])", rf"(?:\\{{{2 * depth + 2}}})"
    return re.compile(
        rf"(?!{_GAP}\+{_GAP}{_STRING_PREFIX}{quote}|/?>|[:)]*+(?:\s|\\{{1,7}}[nr]|\Z))"
        rf"(?:[^\s,;&}}\]\"'`\\]|\\++(?![nrt\"'`])|{pairs}*+\\{{{depth + 1}}}{quote}|{pairs}++(?={quote}))++"
        r"|\\{1,8}'(?=')|''(?='\w[^'\\\r\n]*')",
        re.IGNORECASE,
    )


NESTED_GLUED = tuple(_nested_glued(depth) for depth in range(8))
# What joins two strings with no space, as in "a"+name+"b" and "a".concat("b"). A = or : there names another value.
BETWEEN_RE = re.compile(rf"[^\s,;&}}\]=:\"'`\\]++(?={_ESCAPE}[\"'`])")
# A line end, a quote or a backtick. The apostrophe in "don't" and the three quotes of a long string open nothing.
MARK_RE = re.compile(
    r"[\r\n]|(?<=[a-z]{2})'(?=[a-z])|(?P<escape>\\*+)(?:(?P<long>([\"'])(?:(?P=escape)\3){2})|(?P<mark>[\"'`nr]))|\\++"
)


def open_quotes(text: str) -> tuple[list[int], list[int]]:
    """Each place where the quotes left open change, and which are open from there.

    One bit for each form, and 24 bits up those that JSON opened a string with.
    """
    places: list[int] = []
    states: list[int] = []
    state = 0
    for mark in MARK_RE.finditer(text):
        character, depth = mark.group("mark"), len(mark.group("escape") or "")
        if character and character not in "nr":
            form = quote_form(character, depth)
            state = (state ^ form) & ~(form << 24)
            if state & form and character == '"' and _opens_json_string(text, mark.start()):
                state |= form << 24
        elif character and depth:  # A line end in a JSON string, which stays open.
            state &= sum(quote_form('"', less) * (1 + (1 << 24)) for less in range(min(depth, 8)))
        elif mark.group() in ("\r", "\n"):
            state = 0
        else:
            continue
        places.append(mark.end())
        states.append(state)
    return places, states


UNBROKEN_END_RE = re.compile(r"[\s,;&}\]]")
WORD_RE = re.compile(r"\w")
LINE_END_RE = re.compile(r"[\r\n]")
ANY_LINE_END_RE = re.compile(r"[\r\n]|\\{1,7}[nr]")

LIST_START_RE = re.compile(r"(?:[,(\[]|\s|\\{1,7}[nrt])*+")
COMMENT_RE = re.compile(r"#|//|/\*[^*\r\n]*\*/")
# In brackets: a quote, a bracket or a comment. In a template string: its end, or ${ and what it holds.
CODE_RE = re.compile(r"\\*+[\"'`]|\\++|[(\[{]|[)\]}]|(?<![\w.$&])#|(?<![\w)\].:/])//|/\*[^*\r\n]*\*/")
TEMPLATE_RE = re.compile(r"(?P<escape>\\*+)(?:`|\$\{)|\\++")
# A list whose end isn't in the text goes on over the lines that hold only strings and comments.
LIST_LINE_RE = re.compile(rf"(?:\r\n|\n|\r)[ \t]*(?={_OPENING}|#|//|[)\]])", re.IGNORECASE)

BLOCK_RE = re.compile(r"[|>][0-9+-]{0,2}[ \t]*(?=#|[\r\n]|\\{1,7}[nr])")
BLOCK_LEAD_RE = re.compile(r"[+-]?[ \t]*(?:-[ \t]+)*")


def _block_patterns(depth: int) -> tuple[re.Pattern[str], re.Pattern[str]]:
    """A block's next line that holds text, and where a line ends.

    ``depth`` counts the backslashes before the n that ends each line in a JSON string, 0 for real
    line breaks. A + or - in the first column marks a line of a diff.
    """
    line_break, line_end = r"(?:\r\n|\n|\r)", r"[\r\n]"
    if depth:
        line_break = rf"(?<!\\)\\{{{depth}}}(?:r\\{{{depth}}})?n"
        line_end = rf"(?<!\\)(?:\\{{{depth}}}[rn]|\\{{0,{depth - 1}}}\")|[\r\n]"
    return (
        re.compile(rf"(?:{line_break}[+-]?[ \t]*(?={line_break}))*+{line_break}(?P<lead>[+-]?[ \t]*)(?=\S)"),
        re.compile(line_end),
    )


BLOCK_LINES = tuple(_block_patterns(depth) for depth in range(8))
BLOCK_HOLDERS = tuple(re.compile(rf"(?<!\\)\\{{0,{max(depth - 1, 0)}}}\"") for depth in range(8))

# What may stand before a value is hidden with it, since it may be the value itself: the type in
# ``name: str = "..."``, and YAML's ``&anchor`` and ``!tag``. A bracket in a type is read to its end.
TYPE_START_RE = re.compile(r"[&A-Za-z_\"'\\(\[{]")
TYPE_PART_RE = re.compile(
    r"(?:&?'\w++[ \t]++)?&?(?:(?:const|dyn|keyof|mut|readonly|typeof)[ \t]++)?&?[A-Za-z_][\w.]*+(?:::[\w.]++)*+"
    r"|&|[ \t]*+(?:(?:=>|[<|,])[ \t]*+|[>?]|(?P<bracket>[\[({]))"
)
TYPE_END_RE = re.compile(r"[ \t]*+=(?![=>])(?:\s|\\(?=[\r\n])|\\{1,7}[nrt])*+")
QUOTED_TYPE_END_RE = re.compile(r"[ \t]*+(?:\||=(?![=>]))")
YAML_MARK_RE = re.compile(r"[&!][^\s,\[\]{}]*+[ \t]++(?=[^\s,;}\]])")

# ``=>`` leads to a value only when a string follows, and ``==`` only when that string holds a digit, or the
# marker of a value hidden before: code compares names with each other and with plain words and flags.
_EQUALS = rf"(?:[:?+]=|={{2,3}}(?=\s*{_OPENING}[^\"'`\r\n]*[0-9\[])|=>(?=\s*{_OPENING})|=)"


def _label(name: str, quoted_name: str) -> re.Pattern[str]:
    return re.compile(
        rf"(?:(?P<name_quote>{_ESCAPE}[\"'])(?:{quoted_name})(?P=name_quote)|{NAME_START}(?:{name}))"
        rf"\s*(?:{_EQUALS}|(?P<colon>:))\s*",
        re.IGNORECASE,
    )


ASSIGNMENT_RE = _label(CREDENTIAL_KEY, rf"{CREDENTIAL_KEY}|(?:set-)?cookie")
COOKIE_ASSIGNMENT_RE = _label(r"(?:set-)?cookie", r"(?:set-)?cookie")
AUTH_ASSIGNMENT_RE = _label(r"(?:proxy-)?authorization", r"(?:proxy-)?authorization")
