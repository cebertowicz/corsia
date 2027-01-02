"""Finding credentials in text that holds terminal codes, such as the colours a command prints."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable
import re


Spans = list[tuple[int, int]]

# The escape character is raw, or written as JSON text or source code writes it.
_ESCAPE = r"(?:\x1b|(?<!\\)\\++(?:u001[bB]|x1[bB]|033|e(?=[\[\]()])))"
# An escape character and a backslash end a link or title. Written out, that backslash is two for each one the
# escape has; any more belong to what follows, such as a quote in JSON text.
_WORDS_END = r"(?:\x1b\\|(?P<slashes>\\++)(?:u001[bB]|x1[bB]|033|e)(?P=slashes){1,2})"
_CODE_START = rf"(?:{_ESCAPE}\[|\x9b|(?<!\\)\\++(?:u009[bB]|x9[bB]))"
# What a terminal acts on and doesn't show: a colour or cursor code, a character set, a link or title.
_CODE_RE = re.compile(
    rf"{_CODE_START}[0-?]*+[ -/]*+[@-~]|{_ESCAPE}[()][0-9AB]|{_ESCAPE}[=>78]"
    rf"|(?P<words>{_ESCAPE}\][^\x07\x1b\\\r\n]*+)(?:\x07|\\++(?:u0007|x07|007|a)|{_WORDS_END})"
)
# Every code holds one of these. Looking for them first costs far less than the pattern, and most text has none.
_SIGNS = ("\x1b", "\x9b", "\\u001", "\\u009", "\\x1", "\\x9", "\\033", "\\e")
_MARKER_RE = re.compile(r"\[REDACTED\]?")


def _codes(text: str) -> list[re.Match[str]]:
    return [*_CODE_RE.finditer(text)] if any(sign in text for sign in _SIGNS) else []


def spans_with_codes(text: str, find: Callable[[str], Spans]) -> Spans | None:
    """What ``find`` finds in ``text`` as a terminal shows it, as it is written, and in the words a code holds.

    None when the text holds no terminal code.
    """
    codes = _codes(text)
    if not codes:
        return None
    spans = _as_shown(text, [code.span() for code in codes], find)
    for code in codes:
        if code["words"]:
            spans += [(code.start() + first, code.start() + last) for first, last in find(code["words"])]
    ends = [code.end() for code in codes]
    for first, last in find(text):
        # A value as written may run into a code. Only what stands beside the code is the value.
        at = bisect_right(ends, first)
        while first < last:
            start, after = codes[at].span() if at < len(codes) else (last, last)
            stop = min(start, last)
            if first < stop:
                spans.append((first, stop))
            first, at = max(first, after), at + 1
    # Text that was hidden before holds the marker where a value stood.
    return [(first, last) for first, last in spans if not _MARKER_RE.fullmatch(text, first, last)]


def _as_shown(text: str, codes: Spans, find: Callable[[str], Spans]) -> Spans:
    pieces, shown_at, text_at, shown, end = [], [], [], 0, 0
    for start, after in [*codes, (len(text), len(text))]:
        if start > end:
            pieces.append(text[end:start])
            shown_at.append(shown)
            text_at.append(end)
            shown += start - end
        end = after

    def place(at: int) -> int:
        piece = bisect_right(shown_at, at) - 1
        return text_at[piece] + at - shown_at[piece]

    return [(place(first), place(last - 1) + 1) for first, last in find("".join(pieces)) if first < last]
