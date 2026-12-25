"""Canonical file-write receipt shared with the result observer."""

from pathlib import Path
import re

_WRITE_SUCCESS = re.compile(
    r"^Successfully wrote [0-9]+ bytes to (?P<path>.+)$",
    re.DOTALL,
)


BANNER_DROPPED_NOTE = (
    "Left out line 1 of what you wrote: it was the note a read adds above a shared document, not part of the file."
)


def write_success_result(path: Path, size: int) -> str:
    """Return the canonical native write receipt consumed by the observer."""
    return f"Successfully wrote {size} bytes to {path}"


def write_success_path(result: str) -> Path | None:
    """Read the effective absolute path from a canonical native write receipt.

    Only the receipt's own block is read: whatever another outcome adds after a blank line is
    part of the reply, not of the path.
    """
    match = _WRITE_SUCCESS.fullmatch(result.split("\n\n", 1)[0])
    if match is None:
        return None
    path = Path(match.group("path")).expanduser()
    return path if path.is_absolute() else None
