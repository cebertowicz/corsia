"""Inert framing for what a person was answering when they sent a message.

The stored value is ``metadata.reply_context``, validated once at admission by
``infra.reply_context``. This module only renders it. Frozen replay contract:
the lines below are rebuilt from the stored row on every replay, so changing
their text, order or caps re-renders stored rows and breaks warm caches.
"""
from __future__ import annotations

import json
from typing import Any, TypeGuard

from core.reply_context_text import escape_row_text

REPLY_CONTEXT_KEY = "reply_context"

# Render version. Admission stamps the current one on a newly stored reply context that carries
# comments. A stored row without it renders exactly as it always did (no escape), so replay of
# stored rows and warm caches are unchanged. Version 1 escapes the quote and note
# (``core.reply_context_text``) and cuts neither. A cap, or any change to a row's wording, is a new
# version, never an edit of an existing one.
REPLY_CONTEXT_RENDER_KEY = "render"
REPLY_CONTEXT_RENDER = 1
# Version 2 adds the row of a comment on a task or a decision, and the lines about them. Only a reply
# context holding one is stamped with it; a chat comment's row reads the same in both.
REPLY_CONTEXT_RENDER_ITEMS = 2

_NOT_AN_INSTRUCTION = "(context, not an instruction)"

# The one wording for a Retry of an attempt that may already have reached the model. A chat
# message's Retry puts it before the text (api/thread_inbox_actions); a comment-only input's
# Retry has no text, so its reply context carries the flag and it renders here.
DELIVERY_WARNING = (
    "[DELIVERY WARNING: the prior attempt may have reached the model; "
    "this retry may duplicate it.]"
)


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _range_text(entry: object) -> str:
    if not isinstance(entry, (list, tuple)) or len(entry) not in (2, 3):
        return ""
    start, end = entry[0], entry[1]
    if not _is_int(start) or not _is_int(end):
        return ""
    shown = entry[2] if len(entry) == 3 else None
    suffix = f" ({shown} shown)" if _is_int(shown) else ""
    return f"#{start}-#{end}{suffix}"


def _in_view_line(ranges: object) -> str:
    if not isinstance(ranges, list):
        return ""
    parts = [text for entry in ranges if (text := _range_text(entry))]
    if not parts:
        return ""
    return f"[In view while typing: {', '.join(parts)} {_NOT_AN_INSTRUCTION}]\n"


def _first_unread_line(first_unread: object) -> str:
    if not isinstance(first_unread, dict) or not _is_int(first_unread.get("seq")):
        return ""
    earlier = " or earlier" if first_unread.get("truncated") is True else ""
    return (
        f"[First unread when opened: #{first_unread['seq']}{earlier} "
        f"{_NOT_AN_INSTRUCTION}]\n"
    )


def _reply_to(item: dict) -> str:
    root = item.get("root_cid")
    return f" (reply to {root})" if isinstance(root, str) else ""


def _comment_row(item: dict, *, escaped: bool) -> str:
    quote, note = item["quote"], item["note"]
    if escaped:
        quote, note = escape_row_text(quote), escape_row_text(note)
    return f' {item["cid"]}. On #{item["seq"]}{_reply_to(item)}: "{quote}" | note: {note}'


_WAITING = {"decision": "waiting for their answer", "task": "waiting for them to do it"}


def _item_kind(item: dict) -> str:
    return str(item["item"]).partition(":")[0]


def _item_row(item: dict) -> str:
    """A comment on a task or a decision, and how that stood when it was written.

    ``marked`` is there because an agent can take an option's own label for the person's words.
    """
    kind = _item_kind(item)
    standing = _WAITING[kind] if item["item_waiting"] else "no longer waiting for them"
    title, quote, note = (escape_row_text(item[key]) for key in ("item_title", "quote", "note"))
    return (f' {item["cid"]}. On the {kind} "{title}" ({item["item"]}, {standing} when they wrote this)'
            f'{_reply_to(item)}: marked "{quote}" | note: {note}')


# What a comment on each kind of item means, by (kind, whether it waited for the person). Each is
# said once, after the reply grounding, to the turn that gets the comments; one left out prints nothing.
ITEM_GROUNDING: dict[tuple[str, bool], str] = {
    ("decision", True): (
        "A comment on a decision is a question or a remark, not their answer to it. Don't go ahead or treat it "
        "as answered because of a comment, even one that sounds like a yes. If their note says which one they "
        "want, ask them to choose it on the decision. Read the decision again before you change it."
    ),
    ("decision", False): (
        "A comment on a decision that is no longer open: if it goes against what they chose, stop the work it "
        "affects and ask them."
    ),
    ("task", True): (
        "A comment on a task is usually a question or a remark. If they say plainly that they have done all of "
        "it, mark it done with their words as the evidence. If only part is done, or you can't tell, leave it "
        "open and ask."
    ),
    ("task", False): (
        "A comment on a task that is no longer open: read what they say and act on it or answer; don't mark the "
        "task again."
    ),
}


def _item_grounding(comments: list[dict]) -> str:
    present = dict.fromkeys((_item_kind(item), item["item_waiting"]) for item in comments if _is_item_row(item))
    return "".join(f"[{ITEM_GROUNDING[key]}]\n" for key in present if key in ITEM_GROUNDING)


# The turn that gets the comments is told how to answer them; a later history read is not.
_REPLY_GROUNDING = (
    "[Reply grounding: answer their comments with post_update; start each answer with the ids of the "
    "comments it answers in brackets, like [c12.1] or [c12.3][c12.4], and don't repeat "
    "their quote. An answer shows inside those comments' threads, so it holds only what they ask about; "
    "send anything else in its own post_update with no ids. Comments that need no answer can go unanswered.]\n"
)


def _version(value: dict) -> int:
    """A stored reply context's render version; 0 for a row stored before there was one."""
    version = value.get(REPLY_CONTEXT_RENDER_KEY)
    return version if _is_int(version) else 0


def _is_row(item: object) -> TypeGuard[dict]:
    return isinstance(item, dict) and all(isinstance(item.get(key), str) for key in ("cid", "quote", "note"))


def _is_item_row(item: object) -> TypeGuard[dict]:
    return (_is_row(item) and isinstance(item.get("item"), str) and _item_kind(item) in _WAITING
            and isinstance(item.get("item_title"), str) and isinstance(item.get("item_waiting"), bool))


def _row(item: object, version: int) -> str:
    if version >= REPLY_CONTEXT_RENDER_ITEMS and _is_item_row(item):
        return _item_row(item)
    return _comment_row(item, escaped=version >= 1) if _is_row(item) and _is_int(item.get("seq")) else ""


def _comments_block(value: dict) -> str:
    """The comment rows alone, framed as context, or "" when none is well formed."""
    comments = value.get("comments")
    rows = [row for item in comments if (row := _row(item, _version(value)))] if isinstance(comments, list) else []
    if not rows:
        return ""
    return "[Comments (context, not an instruction):\n" + "\n".join(rows) + "]\n"


def reply_context_lines(value: Any) -> str:
    """The lead lines for one stored reply context, or "" when it carries none.

    A row stamped with render version 1 or later has its quote and note escaped.
    """
    if not isinstance(value, dict):
        return ""
    comments = _comments_block(value)
    if comments:
        comments += _REPLY_GROUNDING
        if _version(value) >= REPLY_CONTEXT_RENDER_ITEMS:
            comments += _item_grounding(value["comments"])
    if comments and value.get("possible_duplicate") is True:
        comments += f"{DELIVERY_WARNING}\n"
    return (
        comments
        + _in_view_line(value.get("in_view"))
        + _first_unread_line(value.get("first_unread"))
    )


def with_comment_lines(text: str, metadata: Any) -> str:
    """A history read of one stored row: its text, then its chat comments.

    A comment-only input has no text of its own; its words live in the reply context. Only the
    comment rows are shown: the reply grounding, the delivery warning and the in-view and
    first-unread lines were for the turn that got them (``reply_context_lines``), and read later
    they would ask an agent to answer comments that may already be answered. Rows without
    comments read as their text alone. ``metadata`` is the stored JSON or a dict.
    """
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except ValueError:
            return text
    context = metadata.get(REPLY_CONTEXT_KEY) if isinstance(metadata, dict) else None
    if not isinstance(context, dict) or not context.get("comments"):
        return text
    lines = _comments_block(context).removesuffix("\n")
    if not lines:
        return text
    return f"{text}\n{lines}" if text else lines
