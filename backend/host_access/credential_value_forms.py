"""Find a credential name and the whole value given to it.

A value is hidden whole however it is written: a string with a prefix, in triple
quotes or a template, joined to another, in brackets, as a YAML block, or as any
of these held in a JSON string. Patterns name the parts; ``_Reader`` follows what
nests or runs over lines and remembers where each part ended, so the time grows
with the text also when many labels' values run far.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
import re

from host_access.credential_value_patterns import (
    ANY_LINE_END_RE, AUTH_ASSIGNMENT_RE, BETWEEN_RE, BLOCK_HOLDERS, BLOCK_LEAD_RE, BLOCK_LINES, BLOCK_RE,
    CLOSING_QUOTE, CODE_RE, COMMENT_RE, COOKIE_ASSIGNMENT_RE, GLUED_RE, HOLDER_RE, JOINED_RE, JSON_ENDS, LINE_END_RE,
    LIST_LINE_RE, LIST_START_RE, LONG_OPENING_RE, NESTED_GLUED, OPENING_RE, QUOTED_TYPE_END_RE,
    STRING_CLOSED_RE, STRING_RE, TEMPLATE_RE, TYPE_END_RE, TYPE_PART_RE, TYPE_START_RE, UNBROKEN_END_RE, WORD_RE,
    YAML_MARK_RE, end_after_break, open_quotes, past_breaks, quote_form,
)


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
    quote: str | None = None  # None when its end isn't in the text.
    depth: int = 0
    long: bool = False


class _Reader:
    """Reads values out of one text. Each answer depends only on the place asked about, so it is kept."""

    def __init__(self, text: str) -> None:
        self.text = text
        self._found: dict[re.Pattern[str], tuple[int, int]] = {}
        self._ends: dict[tuple[object, ...], int] = {}
        self._closings: dict[tuple[bool, int, int], tuple[int, bool]] = {}
        self._places: dict[str, list[int]] = {}
        self._marks: tuple[list[int], list[int]] | None = None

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

    def _all(self, piece: str) -> list[int]:
        if piece not in self._places:
            self._places[piece] = [match.start() for match in re.finditer(re.escape(piece), self.text)]
        return self._places[piece]

    def _open_marks(self, at: int) -> int:
        """The quotes and backticks left open before ``at``, one bit for each form, and 24 bits up those of JSON strings."""
        if self._marks is None:
            self._marks = open_quotes(self.text)
        places, states = self._marks
        before = bisect_right(places, at)
        return states[before - 1] if before else 0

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
                token = (TEMPLATE_RE if template else CODE_RE).search(self.text, at)
                if token is None:
                    result = (len(self.text), False)
                elif template:
                    at = token.end()
                    if (escape := token.group("escape")) is not None and len(escape) % 2 == 0:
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
                        at = self._next(ANY_LINE_END_RE if depth else LINE_END_RE, at)
                    elif found[-1] in "\"'":
                        if found[-1] == '"' and len(found) <= depth:
                            result = (token.start(), False)  # The JSON string that holds the value ends here.
                        elif string := STRING_RE.match(self.text, token.start()):
                            at = self._string_end(string)
            if result is not None:
                at, closed = result
                for _template, states in opened[-1:] if closed else opened:
                    self._closings.update(dict.fromkeys(states, result))
                opened.pop()
                if not closed or not opened:
                    return result

    def _doubled(self, at: int, quote: int, depth: int) -> int | None:
        """In 'it''s', as YAML and SQL write a quote in a string: from the second quote to the next one, or the line's end."""
        mark = "\\" * depth + chr(quote)
        if not self.text.startswith(mark, at) or self.text[at - 2] in "\"'":
            return None
        closing = self.text.find(mark, at + len(mark), line_end := self._next(LINE_END_RE, at))
        return line_end if closing < 0 else closing + len(mark)

    def _string_end(self, string: re.Match[str]) -> int:
        end, quote, escape = string.end(), string.group("quote"), string.group("escape")
        return self._follow(self._doubled, end, ord(quote[-1]), len(escape)) if quote else end

    def _string(self, at: int) -> _String | None:
        """One string, or the rest of the line when a long string's end isn't in the text."""
        if match := STRING_RE.match(self.text, at):
            quote, escape = ("long", "deep") if match.group("long") else ("quote", "escape")
            start, end = match.end(quote), self._string_end(match)
            closed = self.text.endswith(match.group(quote), start, end)
            return _String(
                start, end - len(match.group(quote)) if closed else end, end,
                match.group(quote)[-1], len(match.group(escape)), long=quote == "long",
            )
        opening = LONG_OPENING_RE.match(self.text, at)
        if opening is None:
            return None
        end = self._next(LINE_END_RE, opening.end())
        if opening.group("template"):
            closing, closed = self._closing(opening.end(), template=True)
            if closed:
                return _String(opening.end(), closing - 1, closing, "`")
            end = max(end, self.text.find("`", opening.end()) + 1)
        return _String(at, end, end)

    def _joined(self, at: int, quote: int, depth: int, open_marks: int) -> int | None:
        """After a string: the end of what is glued to it, or of the string that + or nothing joins to it.

        A quote of the same kind with other backslashes, or one left open before the label, closes a string
        that the label stands in. Only a double quote is escaped in JSON, so other kinds differ in depth.
        The opening quote decides before the string is read, so none is read again and again to be turned down.
        """
        if glued := (NESTED_GLUED[depth] if depth else GLUED_RE).match(self.text, at):
            return glued.end()
        joined = JOINED_RE.match(self.text, at)
        between = joined or BETWEEN_RE.match(self.text, at)
        opening = OPENING_RE.match(self.text, between.end() if between else at)
        if opening is None:
            return None
        mark, escaped = opening.group()[-1], opening.group().count("\\")
        closes_holder = escaped != depth and (ord(mark) == quote or (escaped and depth))
        long = mark != "`" and self.text.startswith(("\\" * escaped + mark) * 2, opening.end())
        if closes_holder or joined is None and (long or open_marks & quote_form(mark, escaped)):
            return None
        string = self._string(opening.start())
        return string.end if string and string.quote else None

    def _list_start(self, at: int) -> int | None:
        """Past the brackets, spaces and comments before a list's first item."""
        start = at
        if gap := LIST_START_RE.match(self.text, at):
            start = gap.end()
        if comment := COMMENT_RE.match(self.text, start):
            start = comment.end() if comment.group()[1:2] == "*" else self._next(ANY_LINE_END_RE, start)
        return start if start > at else None

    def _list_line(self, at: int) -> int | None:
        line = LIST_LINE_RE.match(self.text, at)
        return self._next(LINE_END_RE, line.end()) if line else None

    def _bracketed(self, at: int) -> int | None:
        """The end of a list, a pair, or one long string written over several lines; its first item is a string."""
        if self.text[at:at + 1] not in ("(", "["):
            return None
        first = OPENING_RE.match(self.text, self._follow(self._list_start, at))
        if first is None:
            return None
        end, closed = self._closing(at + 1, template=False, depth=first.group().count("\\"))
        return end if closed else min(end, self._follow(self._list_line, self._next(LINE_END_RE, at)))

    def _block_line(self, at: int, lead: int, depth: int) -> int | None:
        next_line, line_end = BLOCK_LINES[depth]
        line = next_line.match(self.text, at)
        return self._next(line_end, line.end()) if line and len(line.group("lead")) > lead else None

    def _block_lead(self, end: int, depth: int) -> int:
        """How far in the name stands on the line that ends at ``end``; its block's lines stand further in."""
        start = self._line_start(end, self._next(LINE_END_RE, end))
        if depth:  # Only the last of the lines held in the JSON string, unless that string starts on it.
            breaks = self._all("\\" * depth + "n")
            if before := bisect_left(breaks, end - depth):
                start = max(start, breaks[before - 1] + depth + 1)
            if self._next(BLOCK_HOLDERS[depth], start) < end:
                return 0
        key = ("block lead", start)
        if key not in self._ends:
            self._ends[key] = BLOCK_LEAD_RE.match(self.text, start).end() - start
        return self._ends[key]

    def _block(self, at: int) -> int | None:
        """The end of a YAML block's last line."""
        header = BLOCK_RE.match(self.text, at)
        if header is None:
            return None
        first_end = depth_end = self._next(ANY_LINE_END_RE, header.end())
        while self.text[depth_end:depth_end + 1] == "\\":
            depth_end += 1
        depth = depth_end - first_end
        end = self._follow(self._block_line, first_end, self._block_lead(first_end, depth), depth)
        return end if end > first_end else None

    def is_written(self, at: int) -> bool:
        """Whether a string, or a bracket whose first item is one, starts at ``at``."""
        return OPENING_RE.match(self.text, at) is not None or self._bracketed(at) is not None

    def _type_part(self, at: int) -> int | None:
        if part := TYPE_PART_RE.match(self.text, at):
            if part.group("bracket") is None:
                return part.end()
            end, closed = self._closing(part.end(), template=False)
            return end if closed else None
        string = self._string(at)
        return string.end if string and QUOTED_TYPE_END_RE.match(self.text, string.end) else None

    def _yaml_mark(self, at: int) -> int | None:
        mark = YAML_MARK_RE.match(self.text, at)
        return mark.end() if mark else None

    def _before(self, label: int, at: int) -> tuple[int, int] | None:
        """The type or YAML marks that start at ``at``: where they end, and where the value after them starts."""
        if TYPE_START_RE.match(self.text, at):
            end = self._follow(self._type_part, at)
            equals = TYPE_END_RE.match(self.text, end) if end > at else None
            if equals and self.is_written(equals.end()) and not self._ends_holder(label, equals.end()):
                return end, equals.end()
        if self.text[at:at + 1] in ("&", "!") and self.text[at - 1].isspace():
            start = self._follow(self._yaml_mark, at)
            if start > at and self.text[start] not in "&!":
                return start, start
        return None

    def _ends_holder(self, label: int, at: int) -> bool:
        """Whether the quote at ``at``, after a =, closes the string that the label opens: "name: abc=" or
        "name: a=b", where b is no prefix. Three quotes before the label open a long string, which one doesn't close."""
        holder = HOLDER_RE.search(self.text, max(0, label - 9), label)
        opening = OPENING_RE.match(self.text, at)
        return bool(holder and opening and HOLDER_RE.search(opening.group()).group() == holder.group())

    def _unbroken(self, label: int, at: int) -> int:
        """Where unquoted text ends: at a space or separator, or in a JSON string as ``end_after_break`` says."""
        end = self._next(UNBROKEN_END_RE, at)
        return min(end, self._next(in_string, at)) if (in_string := end_after_break(self.text, label)) else end

    def value(self, label: int, at: int, *, after_colon: bool) -> LabelledValue | None:
        """The value that starts at ``at``, of the label that starts at ``label``."""
        place = None
        if after_colon and (before := self._before(label, at)):
            place, at = (at, before[0]), before[1]
        unbroken = self._unbroken(label, at)
        string = self._string(at)
        if string:
            end = string.end
            if string.quote and not self.text.startswith(")", end):  # There the call that holds the label ends.
                end = self._follow(self._joined, end, ord(string.quote), string.depth, self._open_marks(label))
            if self.text[at] in "\"'\\":
                unbroken = end
        else:
            end = self._bracketed(at) or (after_colon and self._block(at)) or at
        if end > at:
            # After a prefix, a backtick or a bracket, words that follow with no space are part of the value.
            end = unbroken if self._next(WORD_RE, end) < unbroken else end
            if string and end == string.end and string.start > at:
                return LabelledValue(string.start, string.text_end, "string", place)
            return LabelledValue(at, end, "parts", place)
        return self.words(label, at, place)

    def words(self, label: int, at: int, before: tuple[int, int] | None = None) -> LabelledValue | None:
        end = self._unbroken(label, at)
        return LabelledValue(at, end, "words", before) if end > at else None

    def within(self, in_string: re.Pattern[str], value: LabelledValue, label: int, at: int) -> LabelledValue | None:
        """The value as far as the string that the label stands in goes: a value left open there has no end of its own."""
        if self.text[at] == "'" and STRING_CLOSED_RE.match(self.text, at + 1):
            return None
        end = self._next(CLOSING_QUOTE[in_string], at)
        if not self._closes(CLOSING_QUOTE[in_string], STRING_CLOSED_RE, end):
            return value  # A quote that closes no string is the value's own, in text that isn't JSON.
        if value.start >= end:
            return self.words(label, at) if at < end else None
        return replace(value, end=min(value.end, end))

    def _closes(self, closing: re.Pattern[str], after: re.Pattern[str], at: int) -> bool:
        """Whether the quote that ``closing`` finds at ``at`` closes a string: ``after`` follows it."""
        if (key := ("closed", closing, at)) not in self._ends:
            quote = closing.match(self.text, at)
            self._ends[key] = bool(quote and after.match(self.text, quote.end()))
        return bool(self._ends[key])

    def held_to(self, label: int, at: int) -> int:
        """Where the first of the JSON strings open before ``label`` closes after ``at``."""
        marks = self._open_marks(label) >> 24
        ends = ((*form, self._next(form[0], at)) for depth, form in enumerate(JSON_ENDS) if marks >> depth & 1)
        return min(
            (end for closing, after, end in ends if self._closes(closing, after, end) and not self._spanned(at - 1, end)),
            default=len(self.text),
        )

    def _spanned(self, start: int, at: int) -> bool:
        """Whether a ' or ` string may open from ``start`` on and close past the quote at ``at``, which is then its own."""
        line_end = self._next(LINE_END_RE, at)
        opened = ((places := self._all(quote), bisect_left(places, start), bisect_left(places, at)) for quote in "'`")
        return any(first < here < len(places) and places[here] < line_end for places, first, here in opened)

    def ends_inline_code(self, label: int, at: int) -> bool:
        """Whether the backtick at ``at`` closes the inline code that the label stands in, as in `name:`.

        Only when the backticks before the label are odd in number, on its line and in the text, and the
        line's pair up: a line can also begin by closing a template string.
        """
        if self.text[at:at + 1] != "`":
            return False
        line_end = self._next(LINE_END_RE, label)
        start, name, end = (
            bisect_left(self._all("`"), place) for place in (self._line_start(label, line_end), label, line_end)
        )
        return (name - start) % 2 == 1 and start % 2 == 0 and (end - start) % 2 == 0


def labelled_values(pattern: re.Pattern[str], text: str, hidden: list[tuple[int, int]]) -> Iterator[LabelledValue]:
    """Each label's value, in order, also when the label stands inside the value before it.

    ``hidden`` is what other rules hide. A value that starts there goes no further than the string around its label.
    """
    reader = _Reader(text)
    at = hidden_to = 0
    while label := pattern.search(text, at):
        at = label.end()
        if in_string := end_after_break(text, label.start()):  # The value may start on a later line, as outside JSON.
            at = past_breaks(in_string, text, at, len(text))
        colon = label.group("colon") is not None
        if at < hidden_to and not reader.is_written(at):
            continue  # Unquoted words inside others end where those end, and are hidden already.
        if reader.ends_inline_code(label.start(), at):
            value = reader.words(label.start(), at)
        else:
            value = reader.value(label.start(), at, after_colon=colon)
        if value and in_string:
            value = reader.within(in_string, value, label.start(), at)
        if value is None:
            continue
        # Unquoted words after ``cookie:`` are a header's; after ``authorization`` they are as often a sentence's.
        if value.kind == "words" and (pattern is AUTH_ASSIGNMENT_RE or pattern is COOKIE_ASSIGNMENT_RE and colon):
            continue
        before = bisect_right(hidden, (value.start, len(text))) - 1
        if before >= 0 and value.start < hidden[before][1]:
            value = replace(value, end=min(value.end, reader.held_to(label.start(), value.start)))
            if value.end <= hidden[before][1]:
                continue
        if value.kind == "words":
            hidden_to = value.end
        yield value
