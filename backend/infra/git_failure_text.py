"""The text of a failed git command, as a person or an agent reads it."""

from __future__ import annotations

#: Git can print thousands of lines, and its cause is at the end, so the end is kept.
#: Size: approved by the project owner as a few thousand characters. Six failures of the
#: update check's git calls measured 46 to 246, so an ordinary one is far below it.
GIT_FAILURE_CHARS = 4000
CUT_MARK = "[earlier output cut] "


def git_failure_text(output: str) -> str:
    """The whole message, or its marked last ``GIT_FAILURE_CHARS`` characters."""
    text = output.strip()
    if len(text) <= GIT_FAILURE_CHARS:
        return text
    return CUT_MARK + text[-GIT_FAILURE_CHARS:]
