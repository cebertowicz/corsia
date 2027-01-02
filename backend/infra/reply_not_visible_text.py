"""The words of the Focus reply nudge (``infra.reply_not_visible_wake`` decides when it fires)."""

from __future__ import annotations

NO_REPLY = "NO_REPLY"


def _seen(hidden: str | None) -> str:
    """The quote sentence: a one-line reply whole, a longer one by its first line.

    The agent wrote those words and its own history still holds them whole, so the quote
    only has to say which ones are meant.
    """
    if not hidden:
        return ""
    first, *rest = hidden.split("\n", 1)
    if rest:
        return f' Your last words, which they did not see, began: "{first.rstrip()}"'
    return f' Your last words, which they did not see: "{hidden}"'


def nudge_text(hhmm: str, hidden: str | None) -> str:
    """The approved #1904 wording; the quote sentence only when there are hidden words."""
    return (
        f"No reply is visible to the user after their {hhmm} message.{_seen(hidden)} If you intended to "
        "send a visible response, please use post_update now. If no reply to their last "
        "message was necessary or expected, DO NOT SEND AN UPDATE. "
        f"Instead, answer with exactly {NO_REPLY} and nothing else."
    )


def comment_nudge_text(cids: list[str]) -> str:
    """The wake for comments whose tagged answer is not in their thread; the person did get an update."""
    first = f"[{cids[0]}]"
    if len(cids) == 1:
        return (f"Your answer to the comment {first} is not in its thread. Send it with "
                f"post_update, starting with {first} and then your answer.")
    more = ", and so on" if len(cids) > 2 else ""
    return (f"Your answers to the comments {' '.join(f'[{c}]' for c in cids)} are not in their "
            f"threads. Send them with post_update, each starting with its own tag ({first} first, "
            f"then a blank line and [{cids[1]}]{more}).")


def first_run_nudge_text(hidden: str | None) -> str:
    """The same nudge when setup started and the person has not written yet."""
    return (
        "No reply is visible to the user after setup started." + _seen(hidden) +
        " If you intended to send a visible response, please use post_update now. "
        "If no reply was necessary or expected, DO NOT SEND AN UPDATE. "
        f"Instead, answer with exactly {NO_REPLY} and nothing else."
    )
