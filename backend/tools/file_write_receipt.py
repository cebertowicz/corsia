"""Canonical file-write receipt shared with the result observer."""

import json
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
    """Read the effective absolute path from a canonical native write receipt."""
    match = _WRITE_SUCCESS.fullmatch(result.removesuffix(f"\n{BANNER_DROPPED_NOTE}"))
    if match is None:
        return None
    path = Path(match.group("path")).expanduser()
    return path if path.is_absolute() else None


def with_banner_dropped_note(result: str) -> str:
    """Tell the writer that line 1 of its content was left out, on a receipt of a write that succeeded.

    A managed (JSON) receipt gains a `note` field; the native receipt gains a last line that
    `write_success_path` ignores. Any other result, an error, is returned unchanged.
    """
    try:
        receipt = json.loads(result)
    except ValueError:
        receipt = None
    if isinstance(receipt, dict):
        return json.dumps({**receipt, "note": BANNER_DROPPED_NOTE})
    if _WRITE_SUCCESS.fullmatch(result):
        return f"{result}\n{BANNER_DROPPED_NOTE}"
    return result
