"""Shorten a checkpoint's saved-entry review to the room its fork has.

The review batch is sized for a fork launched at the soft-pressure point. A fork
launched past it has less room, so it loses the entries that do not fit, not the
whole review.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from loguru import logger

#: What stands between the review's fixed text and its JSON list of entries. JSON
#: escapes newlines, so no entry or destination file can hold it.
ENTRIES_HEADING = "\n\nEntries:\n"


def shortened_review(request: Any, fits: Callable[[str], bool]) -> str | None:
    """``request.instruction`` with only the entries that fit, or None when none does.

    The batch's own rule, run again on the room the fork really has: front of the
    queue first, and one that does not fit is passed over, so it never holds back
    the ones behind it. An entry left out gets no verdict and is offered again.
    """
    fixed, heading, listed = request.instruction.rpartition(ENTRIES_HEADING)
    if not heading:
        return None
    entries = json.loads(listed)
    kept: list[dict[str, Any]] = []
    shortened = None
    for entry in entries:
        longer = fixed + heading + json.dumps(
            [*kept, entry], ensure_ascii=False, sort_keys=True,
        )
        if fits(longer):
            kept.append(entry)
            shortened = longer
    if shortened is not None:
        logger.info(
            "placement.review_shortened thread={} checkpoint={} entries={} of={}",
            request.thread_id, request.fork_id, len(kept), len(entries),
        )
    return shortened
