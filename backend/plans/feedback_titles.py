"""A document-feedback task's title: who wrote what, its count phrases and its length trim."""

from __future__ import annotations

from typing import Any

from plans import service
from plans.feedback_items import feedback_item_counts


def comment_phrases(items: list[dict[str, Any]]) -> list[str]:
    """Render distinct ordinary, suggested, and reopened comment categories."""
    comments = [item for item in items if item["kind"] == "comment"]
    reopened = sum(item.get("event") == "reopened" for item in comments)
    ordinary = [item for item in comments if item.get("event") != "reopened"]
    suggestions = sum(item.get("replacement") is not None for item in ordinary)
    plain = len(ordinary) - suggestions
    phrases = []
    if plain:
        phrases.append(f"{plain} comment{'s' if plain != 1 else ''}")
    if suggestions:
        phrases.append(f"{suggestions} suggestion{'s' if suggestions != 1 else ''}")
    if reopened:
        phrases.append(f"{reopened} re-opened comment{'s' if reopened != 1 else ''}")
    return phrases


def trim_title(full: str, suffix: str) -> str:
    """The title cut to the node title limit, keeping its suffix."""
    if len(full) <= service.MAX_NODE_TITLE:
        return full
    if len(suffix) < service.MAX_NODE_TITLE:
        room = service.MAX_NODE_TITLE - len(suffix)
        return f"{full[:room - 1]}…{suffix}"
    return f"{full[:service.MAX_NODE_TITLE - 1]}…"


def task_title(authors: list[str], document: str, items: list[dict[str, Any]]) -> str:
    """The task's title: who wrote what it holds, and what, without saying anyone did what they did not.

    One author is named with what they did. Several authors (a count past two) are named
    together, and once the task holds an edit they only "left feedback", which is true of each;
    comment counts alone are true of the group.
    """
    edits, ordinary, reopened = feedback_item_counts(items)
    phrases = comment_phrases(items)
    if len(authors) == 1:
        author = authors[0]
    elif len(authors) == 2:
        author = " and ".join(authors)
    else:
        author = f"{len(authors)} authors"
    if edits and len(authors) > 1:
        suffix = f" left feedback on {document}"
    elif edits:
        suffix = f" edited {document}"
        if phrases:
            suffix += f" and left {' and '.join(phrases)}"
    elif reopened and not ordinary:
        suffix = f" re-opened {reopened} comment{'s' if reopened != 1 else ''} on {document}"
    else:
        suffix = f" left {' and '.join(phrases)} on {document}"
    return trim_title(author + suffix, suffix)
