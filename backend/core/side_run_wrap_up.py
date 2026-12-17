"""The one wrap-up line a comment side run hears near its wall, and the flag that keeps it one line.

At or after 25 minutes and before the wall, the run's first non-refused tool result carries the wrap-up
below it. Producing the line consumes the run's one turn even where a harness then replaces the result
(``OVER_ROOM_TEXT`` asks the same thing). A restart ends the run, so the flag lives in memory, the same
as the run's other counters. The run's start time and wall belong to ``core.comment_side_run_runtime``,
which owns them; they are read here only when the line is produced.
"""

from __future__ import annotations

import time

# The wrap-up: a side run hears its one wrap-up line on its first non-refused tool result at or after
# this many seconds (the design's 25 minutes), and never at or after the wall.
WRAP_UP_AFTER_SECONDS = 25 * 60

# The once-flag: the runs that have heard the wrap-up. Cleared when a run is forgotten.
_done: set[str] = set()


def wrap_up_line(fork_id: str) -> str | None:
    """The wrap-up line a side run hears once: on its first non-refused tool result at or after 25
    minutes and before its wall, or None. Producing the line consumes the run's one turn even where a
    harness then replaces the result (``OVER_ROOM_TEXT`` asks the same thing)."""
    from core import comment_side_run_runtime as runtime

    started = runtime._started.get(fork_id)
    if started is None or fork_id in _done:
        return None
    elapsed = time.monotonic() - started
    if elapsed < WRAP_UP_AFTER_SECONDS or elapsed >= runtime.SIDE_RUN_WALL_SECONDS:
        return None
    _done.add(fork_id)
    from prompts.comment_side_run import WRAP_UP_LINE

    left = max(1, round((runtime.SIDE_RUN_WALL_SECONDS - elapsed) / 60))
    return WRAP_UP_LINE.format(n=left, plural="" if left == 1 else "s")


def is_done(fork_id: str) -> bool:
    """Whether this run's wrap-up has fired: the end record's ``wrapped_up``."""
    return fork_id in _done


def clear(fork_id: str) -> None:
    """Forget a run's wrap-up flag when the run is forgotten."""
    _done.discard(fork_id)
