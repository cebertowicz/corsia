"""The shorter versions of a checkpoint's saved-entry review.

The review batch is sized for a fork launched at the soft-pressure point. A fork
launched past it has less room, so it is given these to choose from: it loses the
entries that do not fit, not the whole review.
"""

from __future__ import annotations

import json
from typing import Any

from loguru import logger

#: What stands between the review's fixed text and its JSON list of entries. JSON
#: escapes newlines, so no entry or destination file can hold it.
ENTRIES_HEADING = "\n\nEntries:\n"


def _entries(text: str) -> list[dict[str, Any]]:
    return json.loads(text.rpartition(ENTRIES_HEADING)[2])


def review_alternatives(block: str) -> list[str]:
    """``block``, then what to send in its place when it does not fit, best first.

    Entries come off the end, so the ones that have waited longest stay. After
    those comes each later entry alone: one too long for the fork then never
    holds back the ones behind it.
    """
    fixed, heading, _ = block.rpartition(ENTRIES_HEADING)
    if not heading:
        return [block]
    entries = _entries(block)
    parts = [entries[:count] for count in range(len(entries), 0, -1)]
    parts += [[entry] for entry in entries[1:]]
    return [
        fixed + heading + json.dumps(part, ensure_ascii=False, sort_keys=True)
        for part in parts
    ]


def log_shortened(request: Any, sent: str) -> None:
    """Say how many of the batch's entries the fork had room for."""
    logger.info(
        "placement.review_shortened thread={} checkpoint={} entries={} of={}",
        request.thread_id, request.fork_id,
        len(_entries(sent)), len(_entries(request.instruction)),
    )
