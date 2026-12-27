"""Here-document bodies in the reviewer's view of a Bash command.

The token redactor passed in as ``redact`` (``host_access.redaction``) stays
the only credential classifier. This module feeds it a body's words, line by
line, and builds the view that shows each body as written.
"""

from __future__ import annotations

from itertools import chain
from typing import Callable, Iterable, Sequence

from host_access.shell_credential_positions import header_word_count, plain_word_indices
from host_access.shell_view import ShellCommandRedaction, heredoc_view
from host_access.shell_view import shell_words, split_heredocs

TokenRedactor = Callable[
    [Sequence[str], "frozenset[int] | None"], ShellCommandRedaction
]
_LineWords = tuple[tuple[str, ...], frozenset[int]]
_QUOTE_MARKS = "'\"`"


def _line_words(line: str) -> _LineWords:
    """A body line's shell words, or its whitespace words if shlex cannot split it.

    A body is data, so prose with an unbalanced quote (``it's``) must not
    stop the scan. Quote marks are dropped from the ends of fallback words so
    a quoted credential label still reads as that label.
    """
    try:
        words = shell_words(line)
    except ValueError:
        return (
            tuple(word.strip(_QUOTE_MARKS) or word for word in line.split()),
            frozenset(),
        )
    return words, plain_word_indices(line, words)


def _body_lines(body: str) -> Iterable[_LineWords]:
    return map(_line_words, body.split("\n"))


def _awaiting_value(
    words: tuple[str, ...], plain: frozenset[int], redact: TokenRedactor
) -> tuple[str, ...]:
    """The header words that end ``words`` with their value still to come, if any."""
    for start in range(max(len(words) - 2, 0), len(words)):
        if header_word_count(words, start) == len(words) - start:
            # Only the redactor knows: after ``-H`` such a word is the whole header, and no value follows.
            follows = redact((*words, "next"), plain).tokens[-1] != "next"
            return words[start:] if follows else ()
    return ()


def _redact_lines(
    lines: Iterable[_LineWords | None], redact: TokenRedactor
) -> tuple[tuple[str, ...], ShellCommandRedaction]:
    """Return the raw words of ``lines`` and their redaction, scanned line by line.

    A header word can end one line with its value on the next, so it leads the next line's scan.
    ``None`` between lines means the text before it ends there and awaits nothing.
    """
    raw: list[str] = []
    safe: list[str] = []
    redactions = literals = 0
    awaiting: tuple[str, ...] = ()
    for entry in lines:
        if entry is None:
            awaiting = ()
            continue
        words, plain = line, _ = entry
        if not line:
            continue
        lead, item = 0, redact(line, plain)
        if awaiting and not item.literal_credentials:  # Else it is refused already, with its own value hidden.
            lead = len(awaiting)
            words = (*awaiting, *line)
            plain = frozenset(index + lead for index in plain)
            item = redact(words, plain)
        awaiting = _awaiting_value(words, plain, redact)
        raw.extend(line)
        safe.extend(item.tokens[lead:])
        redactions += item.redactions
        literals += item.literal_credentials
    return tuple(raw), ShellCommandRedaction(tuple(safe), redactions, literals)


def redacted_body(
    body: str, redact: TokenRedactor
) -> ShellCommandRedaction | None:
    """Redact a body's words, or ``None`` if it cannot be."""
    try:
        return _redact_lines(_body_lines(body), redact)[1]
    except ValueError:
        return None


def redacted_words(
    text: str, redact: TokenRedactor
) -> ShellCommandRedaction | None:
    """Redact the shell words of ``text``, or ``None`` if it cannot be."""
    try:
        words = shell_words(text)
        return redact(words, plain_word_indices(text, words))
    except ValueError:
        return None


def verbatim_heredocs(
    command: str,
    tokens: Sequence[str],
    redacted: ShellCommandRedaction,
    redact: TokenRedactor,
    marker: str,
) -> ShellCommandRedaction:
    """Show here-document bodies as written instead of shell-tokenized.

    ``redacted`` remains the only credential classifier. The verbatim view is
    used only when every shown part re-tokenizes to a redaction fixed point
    that retains no raw token the classifier replaced; otherwise the token
    view stands.
    """
    view = heredoc_view(command, tokens, redacted.tokens, marker)
    if view is None:
        return redacted
    shell_text, heredocs, hidden = view
    bodies = [item.body for item in heredocs]
    shell = redacted_words(shell_text, redact)
    shown = [redacted_body(body, redact) for body in bodies]
    clean = [item for item in shown if item is not None and not item.redactions]
    if shell is None or len(clean) != len(shown):
        return redacted
    words = [word for item in clean for word in item.tokens]
    texts = [*shell.tokens, *words, *bodies]
    if any(value in text for value in hidden for text in texts):
        return redacted
    return ShellCommandRedaction(
        tokens=shell.tokens,
        redactions=sum(
            text.count(marker) for text in [*shell.tokens, *bodies]
        ),
        literal_credentials=redacted.literal_credentials,
        heredocs=heredocs,
    )


def redact_split_command(
    command: str, redact: TokenRedactor, marker: str
) -> ShellCommandRedaction | None:
    """Redact a command whose here-document bodies shlex cannot split.

    The shell part is tokenized strictly and each body is scanned line by
    line. Returns the verbatim here-document view, or the line-scanned token
    view when that cannot be built (a body holding a credential), or
    ``None`` when the command has no exactly split here-document.
    """
    split = split_heredocs(command)
    if split is None:
        return None
    shell_text, heredocs = split
    try:
        tokens = shell_words(shell_text)
    except ValueError:
        return None
    shell: list[_LineWords | None] = [(tokens, plain_word_indices(shell_text, tokens))]
    last_line = command.rstrip().rpartition("\n")[2]
    if last_line.strip() != heredocs[-1].delimiter.strip():
        shell.append(None)  # Shell text follows the bodies, so no body follows its last word.
    bodies = chain.from_iterable(_body_lines(heredoc.body) for heredoc in heredocs)
    raw, classified = _redact_lines(chain(shell, bodies), redact)
    return verbatim_heredocs(command, raw, classified, redact, marker)
