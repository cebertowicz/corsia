"""What a knowledge search shows of an entry, always cut from text whose passwords and keys are already hidden."""

from __future__ import annotations

import re

from loguru import logger

from host_access.credential_sanitizer import sanitize_credential_text


def line_snippet(content: str, pattern: re.Pattern[str]) -> str:
    """The first two lines that match, leaving out headings; empty when what matched is hidden."""
    lines = matching_lines(_hidden(content), pattern)
    return " … ".join([line for line in lines if not line.startswith("#")][:2])


def window_snippet(content: str, pattern: re.Pattern[str]) -> str:
    """The first match with 60 characters either side; empty when what matched is hidden."""
    hidden = _hidden(content)
    m = pattern.search(hidden)
    return "…" + hidden[max(0, m.start() - 60):m.end() + 60].strip() + "…" if m else ""


def matching_lines(text: str, pattern: re.Pattern[str]) -> list[str]:
    """What a search may show of the lines that match. As in ripgrep, only a newline ends a line."""
    matching = (line for line in text.removeprefix("\ufeff").split("\n") if pattern.search(line))
    return [shown for line in matching for shown in shown_lines(line)]


def shown_lines(text: str) -> list[str]:
    """The lines of ``text`` a search may show: not blank, and not an entry's own header."""
    lines = (line.strip() for line in text.splitlines())
    return [
        line for line in lines
        if line and line != "---" and not re.match(r"(id|category|created_at|updated_at):", line)
    ]


def _hidden(content: str) -> str:
    """An entry's whole text with passwords and keys hidden, or nothing when that fails."""
    try:
        return sanitize_credential_text(content)
    except Exception as e:
        logger.warning(f"KB entry shown without a snippet: {type(e).__name__}")  # its text can hold the entry's
        return ""
