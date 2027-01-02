"""The pause lines a plan's thread is told (rules 1 and 5), split from ``prompts.plan_wakes``,
which re-exports them so readers keep one import path."""

from __future__ import annotations

#: Rule 1 (#1970): a Turn running when its plan is paused is told, not killed.
#: ``{how}`` names the pause that reached a worker from the agent above it.
WAKE_PAUSED = (
    "[CORSIA plan] Your plan was paused{how} while this Turn was running."
    " Stop at the next safe point: finish or back out the step in hand, note in"
    " your plan where you stopped, and end this Turn. Start nothing new."
)
PAUSED_WITH_PARENT = " together with the agent that started you"
#: Rule 5 (#1973): every input a paused agent receives opens with this line,
#: the same for every harness and model. Rule 4 (#1975) will enforce it.
PAUSED_LINE = (
    "[Paused since {since}. In this Turn do only what the user's own "
    "message here asks; otherwise read, reply and update your plan, and change "
    "nothing else. The person or their conductor resumes.]"
)


def paused_line(since: str) -> str:
    """Return the line opening an input stamped with its plan's pause time."""
    return PAUSED_LINE.format(since=since[:16].replace("T", " ") + " UTC") + "\n\n"
