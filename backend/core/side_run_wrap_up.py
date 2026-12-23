"""The one wrap-up line a comment side run hears near its wall.

At or after 25 minutes and before the wall, the run's first non-refused tool result carries the wrap-up
below it. Producing the line consumes the run's one turn even where a harness then replaces the result
(``OVER_ROOM_TEXT`` asks the same thing).

This is the pure decision: the caller passes the run's start, the clock reading and the wall, and this
returns the line only in the window that earns one. The once-a-run flag lives with the runtime's other
per-run state (``core.comment_side_run_state``); the runtime's ``owed_wrap_up`` checks and sets it around this
call, so a restart ends the run and the line is never heard twice."""

from __future__ import annotations

# The wrap-up: a side run hears its one wrap-up line on its first non-refused tool result at or after
# this many seconds (the design's 25 minutes), and never at or after the wall.
WRAP_UP_AFTER_SECONDS = 25 * 60


def wrap_up_line(started: float, now: float, wall: float) -> str | None:
    """The wrap-up line when this run is at or after 25 minutes and before its wall, or None.

    ``started`` is when the run began (a monotonic reading), ``now`` the clock reading, ``wall`` the
    run's wall in seconds. Producing the line consumes the run's one turn even where a harness then
    replaces the result. Past the wall the run has already been stopped, so it earns no line here."""
    elapsed = now - started
    if elapsed < WRAP_UP_AFTER_SECONDS or elapsed >= wall:
        return None
    from prompts.comment_side_run import WRAP_UP_LINE

    left = max(1, round((wall - elapsed) / 60))
    return WRAP_UP_LINE.format(n=left, plural="" if left == 1 else "s")