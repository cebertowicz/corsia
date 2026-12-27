"""Find a credential name and the whole value given to it.

A value is hidden whole however it is written: a string with a prefix, in triple
quotes or a template, joined to another, in brackets, as a YAML block, or as any
of these held in a JSON string. Patterns name the parts; ``_Reader`` follows what
nests or runs over lines and remembers where each part ended, so the time grows
with the text also when many labels' values run far.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Iterator
from dataclasses import dataclass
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


_STRING_RE = re.compile(
    rf"{_STRING_PREFIX}(?:"
    rf"(?P<long>(?P<deep>{_ESCAPE})(?P<mark>[\"'])(?:(?P=deep)(?P=mark)){{2}})" + _to_closing("deep", "long", r"[\s\S]")
    + rf"|(?P<quote>(?P<escape>{_ESCAPE})[\"'])(?!(?P=quote){{2}})" + _to_closing("escape", "quote", ".")
    # 'it''s': YAML and SQL write a quote inside a string as two. One left open hides its line.
    + r"(?:(?<=[^\"'][\"'])(?P=quote)(?:.*?(?P=quote)|[^\r\n]*))*)",
    re.IGNORECASE,
)
_OPENING_RE = re.compile(_OPENING, re.IGNORECASE)
_HOLDER_RE = re.compile(r"(?<![\\\"'`])\\{0,7}[\"'`]\Z")
_LONG_OPENING_RE = re.compile(rf"{_STRING_PREFIX}{_ESCAPE}(?:\"\\*\"\\*\"|'\\*'\\*'|(?P<template>`))", re.IGNORECASE)
_GAP = r"(?:\s|\\{1,7}[nrt])*+"
_JOINED_RE = re.compile(rf"{_GAP}\+{_GAP}(?={_OPENING})", re.IGNORECASE)
# In a shell, 'abc'def is one value.
_GLUED_RE = re.compile(r"[\w$][^\s,;&}\])\"'`\\]*")
_UNBROKEN_END_RE = re.compile(r"[\s,;&}\]]")
_WORD_RE = re.compile(r"\w")
_LINE_END_RE = re.compile(r"[\r\n]")
_ANY_LINE_END_RE = re.compile(r"[\r\n]|\\{1,7}[nr]")

_LIST_START_RE = re.compile(r"(?:[,(\[]|\s|\\{1,7}[nrt])*+")
_COMMENT_RE = re.compile(r"#|//|/\*[^*\r\n]*\*/")
# In brackets: a quote, a bracket or a comment. In a template string: its end, or ${ and what it holds.
_CODE_RE = re.compile(r"\\*[\"'`]|[(\[{]|[)\]}]|(?<![\w.$&])#|(?<![\w)\].:/])//|/\*[^*\r\n]*\*/")
_TEMPLATE_RE = re.compile(r"(?P<escape>\\*)(?:`|\$\{)")
# A list whose end isn't in the text goes on over the lines that hold only strings and comments.
_LIST_LINE_RE = re.compile(rf"(?:\r\n|\n|\r)[ \t]*(?={_OPENING}|#|//|[)\]])", re.IGNORECASE)

_BLOCK_RE = re.compile(r"[|>][0-9+-]{0,2}[ \t]*(?=#|[\r\n]|\\{1,7}[nr])")
_BLOCK_LEAD_RE = re.compile(r"[+-]?[ \t]*(?:-[ \t]+)*")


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


_BLOCK_LINES = tuple(_block_patterns(depth) for depth in range(8))

# What may stand before a value is hidden with it, since it may be the value itself: the type in
# ``name: str = "..."``, and YAML's ``&anchor`` and ``!tag``.
_TYPE_RE = re.compile(
    r"(?P<before>&?[A-Za-z_][\w.]*+(?:[ \t]*+[\[\]<>|,?](?:[ \t]*+&?[A-Za-z_][\w.]*+)?)*+)[ \t]*=(?![=>])[ \t]*"
)
_YAML_MARKS_RE = re.compile(
    r"(?<=\s)(?P<before>[&!][^\s,\[\]{}]*+(?:[ \t]++[&!][^\s,\[\]{}]*+)*+)[ \t]++(?=[^\s,;&}\]])"
)

# ``=>`` leads to a value only when a string follows, and ``==`` only when that string holds a digit, or the
# marker of a value hidden before: code compares names with each other and with plain words and flags.
_EQUALS = rf"(?:[:?+]=|={{2,3}}(?=\s*{_OPENING}[^\"'`\r\n]*[0-9\[])|=>(?=\s*{_OPENING})|=)"


def _label(name: str, quoted_name: str) -> re.Pattern[str]:
    return re.compile(
        rf"(?:(?P<name_quote>{_ESCAPE}[\"'])(?:{quoted_name})(?P=name_quote)|(?<![A-Za-z0-9_-])(?:{name}))"
        rf"\s*(?:{_EQUALS}|(?P<colon>:))\s*",
        re.IGNORECASE,
    )


ASSIGNMENT_RE = _label(CREDENTIAL_KEY, rf"{CREDENTIAL_KEY}|(?:set-)?cookie")
COOKIE_ASSIGNMENT_RE = _label(r"(?:set-)?cookie", r"(?:set-)?cookie")
AUTH_ASSIGNMENT_RE = _label(r"(?:proxy-)?authorization", r"(?:proxy-)?authorization")
_LINE_BREAK_RE = re.compile(r"\r\n|\n|\r")


def line_breaks(text: str) -> str:
    """The text's own line breaks: hiding a value over several lines keeps the line count."""
    return "".join(_LINE_BREAK_RE.findall(text))


@dataclass(frozen=True)
class LabelledValue:
    """Where a value stands: inside its quotes when it is one string, else all of it."""

    start: int
    end: int
    kind: str  # "string"; "words" for unquoted text up to a space or separator; else "parts"
    before: tuple[int, int] | None = None


@dataclass(frozen=True)
class _String:
    start: int
    text_end: int
    end: int
    depth: int = 0


class _Reader:
    """Reads values out of one text. Each answer depends only on the place asked about, so it is kept."""

    def __init__(self, text: str) -> None:
        self.text = text
        self._found: dict[re.Pattern[str], tuple[int, int]] = {}
        self._ends: dict[tuple[object, ...], int] = {}
        self._closings: dict[tuple[bool, int, int], tuple[int, bool]] = {}
        self._backticks: list[int] | None = None

    def _next(self, pattern: re.Pattern[str], at: int) -> int:
        """Where ``pattern`` is next found, or the end of the text."""
        asked, found = self._found.get(pattern, (0, -1))
        if not asked <= at <= found:
            match = pattern.search(self.text, at)
            found = match.start() if match else len(self.text)
            self._found[pattern] = (at, found)
        return found

    def _follow(self, step: Callable[..., int | None], at: int, *about: int) -> int:
        """The place from which ``step`` goes no further."""
        passed: list[tuple[object, ...]] = []
        while (key := (step.__name__, *about, at)) not in self._ends:
            passed.append(key)
            following = step(at, *about)
            if following is None:
                self._ends[key] = at
            else:
                at = following
        end = self._ends[key]
        self._ends.update(dict.fromkeys(passed, end))
        return end

    def _line_start(self, at: int, line_end: int) -> int:
        key = ("line start", line_end)
        if key not in self._ends:
            start = self.text.rfind("\n", 0, at) + 1
            self._ends[key] = max(start, self.text.rfind("\r", start, at) + 1)
        return self._ends[key]

    def _closing(self, at: int, *, template: bool, depth: int = 0) -> tuple[int, bool]:
        """Where the template string or bracket opened before ``at`` closes, or where the reading had to stop."""
        opened: list[tuple[bool, list[tuple[bool, int, int]]]] = [(template, [])]
        while True:
            template, passed = opened[-1]
            state = (template, depth, at)
            result = self._closings.get(state)
            if result is None:
                passed.append(state)
                token = (_TEMPLATE_RE if template else _CODE_RE).search(self.text, at)
                if token is None:
                    result = (len(self.text), False)
                elif template:
                    at = token.end()
                    if len(token.group("escape")) % 2 == 0:
                        if token.group().endswith("`"):
                            result = (at, True)
                        else:
                            opened.append((False, []))
                else:
                    at, found = token.end(), token.group()
                    if found in ")]}":
                        result = (at, True)
                    elif found in "([{":
                        opened.append((False, []))
                    elif found == "`":
                        opened.append((True, []))
                    elif found in ("#", "//"):
                        at = self._next(_ANY_LINE_END_RE if depth else _LINE_END_RE, at)
                    elif found[-1] in "\"'":
                        if found[-1] == '"' and len(found) <= depth:
                            result = (token.start(), False)  # The JSON string that holds the value ends here.
                        elif string := _STRING_RE.match(self.text, token.start()):
                            at = string.end()
            if result is not None:
                at, closed = result
                for _template, states in opened[-1:] if closed else opened:
                    self._closings.update(dict.fromkeys(states, result))
                opened.pop()
                if not closed or not opened:
                    return result

    def _string(self, at: int) -> _String | None:
        """One string, or the rest of the line when a long string's end isn't in the text."""
        if match := _STRING_RE.match(self.text, at):
            quote, escape = ("long", "deep") if match.group("long") else ("quote", "escape")
            start, end = match.end(quote), match.end()
            closed = self.text.endswith(match.group(quote), start, end)
            return _String(start, end - len(match.group(quote)) if closed else end, end, len(match.group(escape)))
        opening = _LONG_OPENING_RE.match(self.text, at)
        if opening is None:
            return None
        end = self._next(_LINE_END_RE, opening.end())
        if opening.group("template"):
            closing, closed = self._closing(opening.end(), template=True)
            if closed:
                return _String(opening.end(), closing - 1, closing)
            end = max(end, self.text.find("`", opening.end()) + 1)
        return _String(at, end, end)

    def _joined(self, at: int, depth: int) -> int | None:
        """After a string: the end of what is glued to it, or of the string that + joins to it."""
        if glued := _GLUED_RE.match(self.text, at):
            return glued.end()
        joined = _JOINED_RE.match(self.text, at)
        string = self._string(joined.end()) if joined else None
        return string.end if string and string.depth == depth else None

    def _list_start(self, at: int) -> int | None:
        """Past the brackets, spaces and comments before a list's first item."""
        start = at
        if gap := _LIST_START_RE.match(self.text, at):
            start = gap.end()
        if comment := _COMMENT_RE.match(self.text, start):
            start = comment.end() if comment.group()[1:2] == "*" else self._next(_ANY_LINE_END_RE, start)
        return start if start > at else None

    def _list_line(self, at: int) -> int | None:
        line = _LIST_LINE_RE.match(self.text, at)
        return self._next(_LINE_END_RE, line.end()) if line else None

    def _bracketed(self, at: int) -> int | None:
        """The end of a list, a pair, or one long string written over several lines; its first item is a string."""
        if self.text[at:at + 1] not in ("(", "["):
            return None
        first = _OPENING_RE.match(self.text, self._follow(self._list_start, at))
        if first is None:
            return None
        end, closed = self._closing(at + 1, template=False, depth=first.group().count("\\"))
        return end if closed else min(end, self._follow(self._list_line, self._next(_LINE_END_RE, at)))

    def _block_line(self, at: int, lead: int, depth: int) -> int | None:
        next_line, line_end = _BLOCK_LINES[depth]
        line = next_line.match(self.text, at)
        return self._next(line_end, line.end()) if line and len(line.group("lead")) > lead else None

    def _block_lead(self, end: int, depth: int) -> int:
        """How far in the name stands on the line that ends at ``end``; its block's lines stand further in."""
        key = ("block lead", depth, end)
        if key not in self._ends:
            start = self._line_start(end, self._next(_LINE_END_RE, end))
            if depth:  # Only the last of the lines held in the JSON string.
                line_break = "\\" * depth + "n"
                start = max(start, self.text.rfind(line_break, start, end) + len(line_break))
            lead = _BLOCK_LEAD_RE.match(self.text, start, end)
            holder = depth and re.search(rf"(?<!\\)\\{{0,{depth - 1}}}\"", self.text[start:end])
            self._ends[key] = len(lead.group()) if lead and not holder else 0
        return self._ends[key]

    def _block(self, at: int) -> int | None:
        """The end of a YAML block's last line."""
        header = _BLOCK_RE.match(self.text, at)
        if header is None:
            return None
        first_end = depth_end = self._next(_ANY_LINE_END_RE, header.end())
        while self.text[depth_end:depth_end + 1] == "\\":
            depth_end += 1
        depth = depth_end - first_end
        end = self._follow(self._block_line, first_end, self._block_lead(first_end, depth), depth)
        return end if end > first_end else None

    def is_written(self, at: int) -> bool:
        """Whether a string, or a bracket whose first item is one, starts at ``at``."""
        return _OPENING_RE.match(self.text, at) is not None or self._bracketed(at) is not None

    def _ends_holder(self, label: int, at: int) -> bool:
        """Whether the quote at ``at``, straight after a =, closes the string that the label opens: "name: abc=" or
        "name: a=b", where b is no prefix. Three quotes before the label open a long string, which one doesn't close."""
        holder = _HOLDER_RE.search(self.text, max(0, label - 9), label)
        opening = _OPENING_RE.match(self.text, at)
        return bool(
            holder and opening and self.text[at - 1] == "="
            and _HOLDER_RE.search(opening.group()).group() == holder.group()
        )

    def value(self, label: int, at: int, *, after_colon: bool) -> LabelledValue | None:
        """The value that starts at ``at``, of the label that starts at ``label``."""
        before = None
        if after_colon:
            before = _TYPE_RE.match(self.text, at)
            if before is None or not self.is_written(before.end()) or self._ends_holder(label, before.end()):
                before = _YAML_MARKS_RE.match(self.text, at)
        place, at = (before.span("before"), before.end()) if before else (None, at)
        unbroken = self._next(_UNBROKEN_END_RE, at)
        string = self._string(at)
        if string:
            end = self._follow(self._joined, string.end, string.depth)
            if self.text[at] in "\"'\\":
                unbroken = end
        else:
            end = self._bracketed(at) or self._block(at) or at
        if end > at:
            # After a prefix, a backtick or a bracket, words that follow with no space are part of the value.
            end = unbroken if self._next(_WORD_RE, end) < unbroken else end
            if string and end == string.end and string.start > at:
                return LabelledValue(string.start, string.text_end, "string", place)
            return LabelledValue(at, end, "parts", place)
        return self.words(at, place)

    def words(self, at: int, before: tuple[int, int] | None = None) -> LabelledValue | None:
        end = self._next(_UNBROKEN_END_RE, at)
        return LabelledValue(at, end, "words", before) if end > at else None

    def ends_inline_code(self, label: int, at: int) -> bool:
        """Whether the backtick at ``at`` closes the inline code that the label stands in, as in `name:`.

        Only when the backticks before the label are odd in number, on its line and in the text, and the
        line's pair up: a line can also begin by closing a template string.
        """
        if self.text[at:at + 1] != "`":
            return False
        if self._backticks is None:
            self._backticks = [match.start() for match in re.finditer("`", self.text)]
        line_end = self._next(_LINE_END_RE, label)
        start, name, end = (
            bisect_left(self._backticks, place) for place in (self._line_start(label, line_end), label, line_end)
        )
        return (name - start) % 2 == 1 and start % 2 == 0 and (end - start) % 2 == 0


def labelled_values(pattern: re.Pattern[str], text: str) -> Iterator[LabelledValue]:
    """Each label's value, in order, also when the label stands inside the value before it."""
    reader = _Reader(text)
    at = hidden_to = 0
    while label := pattern.search(text, at):
        at = label.end()
        colon = label.group("colon") is not None
        if at < hidden_to and not reader.is_written(at):
            continue  # Unquoted words inside others end where those end, and are hidden already.
        if reader.ends_inline_code(label.start(), at):
            value = reader.words(at)
        else:
            value = reader.value(label.start(), at, after_colon=colon)
        if value is None:
            continue
        # Unquoted words after ``cookie:`` are a header's; after ``authorization`` they are as often a sentence's.
        if value.kind == "words" and (pattern is AUTH_ASSIGNMENT_RE or pattern is COOKIE_ASSIGNMENT_RE and colon):
            continue
        if value.kind == "words":
            hidden_to = value.end
        yield value
