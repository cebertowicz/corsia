"""Admission rules for the reply context a human message carries.

The client sends what the person was answering: the message ranges in view
while they typed, the first message they had not read, and their comments.
Admission checks each item against the thread and stores the
result once as ``metadata.reply_context``; ``core.reply_context`` renders it. A
bad view item is dropped with a recorded reason and the message still sends:
delivery never waits on what was in view. Comments are the person's own words,
so a comment that fails refuses the whole input instead (``RejectedComments``).
"""
from __future__ import annotations

import json
import logging
import sqlite3
from collections import Counter
from typing import Any, TypeGuard

from core.reply_context import REPLY_CONTEXT_RENDER, REPLY_CONTEXT_RENDER_ITEMS, REPLY_CONTEXT_RENDER_KEY
from infra.chat_comment_ids import format_cid, is_item_key, parse_cid
from infra.failure_reference import new_error_reference
from infra.message_update_schema import not_replaced_sql

logger = logging.getLogger(__name__)

# Drop reasons that mean the place a comment quotes is no longer in its chat, so no resend can store it.
_QUOTE_GONE = frozenset({"invalid_seq", "invalid_offsets", "not_agent_message", "item_not_found", "invalid_root"})

# The most text a comment on a task or a decision keeps on each side of its quote.
ITEM_SIDE_CHARS = 32


class RejectedComments(ValueError):
    """Submitted comments failed admission; ``positions`` are 1-based, empty when unknown.

    Its text is shown to the person in chat's composer: which comments, and what to do. The
    composer keeps the draft when a send is refused. ``cause`` names the failure for a
    surface that words it itself: ``comment_check_failed`` (a system failure, logged under
    ``reference``), ``comment_quote_gone`` or ``comment_invalid``.
    """

    def __init__(self, positions: list[int], *, reference: str | None = None, quote_gone: bool = False):
        self.reference = reference
        self.cause = (
            "comment_check_failed" if reference else "comment_quote_gone" if quote_gone else "comment_invalid"
        )
        if reference:
            super().__init__(
                "Couldn’t check your comments, so nothing was sent. Your message and comments "
                f"are kept: try sending again. Reference: {reference}"
            )
            self.positions = positions
            return
        if not positions:
            which, them = "Your comments", "them"
        elif len(positions) == 1:
            which, them = f"Comment {positions[0]}", "that comment"
        else:
            listed = ", ".join(str(position) for position in positions[:-1])
            which, them = f"Comments {listed} and {positions[-1]}", "those comments"
        super().__init__(
            f"{which} couldn’t be matched to text in this chat, so nothing was sent. "
            f"Your message and comments are kept: remove {them} and send again."
        )
        self.positions = positions


def require_every_comment(raw: object, stored: dict | None, dropped: list[dict] | None = None) -> None:
    """Raise ``RejectedComments`` unless every submitted comment was stored.

    A comments drop that carries a ``reference`` was a system failure, logged under it.
    """
    submitted = raw.get("comments") if isinstance(raw, dict) else None
    if submitted is None:
        return
    failed = next((item for item in dropped or [] if item["field"] == "comments" and "reference" in item), None)
    if submitted and failed:
        raise RejectedComments([], reference=failed["reference"])
    if not isinstance(submitted, list):
        raise RejectedComments([])
    kept = {
        parsed[1]
        for item in (stored or {}).get("comments") or []
        if isinstance(item, dict) and (parsed := parse_cid(item.get("cid"))) is not None
    }
    missing = [position for position in range(1, len(submitted) + 1) if position not in kept]
    if missing:
        reasons = {item["reason"] for item in dropped or [] if item["field"] == "comments"
                   and item.get("index", -1) + 1 in missing}
        raise RejectedComments(missing, quote_gone=bool(reasons & _QUOTE_GONE))


def has_comment_candidates(raw: object) -> bool:
    """Whether an input presents any comments for admission to validate."""
    return isinstance(raw, dict) and isinstance(raw.get("comments"), list) and bool(raw["comments"])


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _dropped(field: str, reason: str, **detail: Any) -> dict:
    return {"field": field, "reason": reason, **detail}


def _range(raw: object, newest: int) -> tuple[int, int, int | None] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) not in (2, 3):
        return None
    start, end = raw[0], raw[1]
    if not _is_int(start) or not _is_int(end) or not 1 <= start <= end <= newest:
        return None
    shown = raw[2] if len(raw) == 3 else None
    if _is_int(shown):
        return start, end, min(max(shown, 1), end - start + 1)
    return start, end, None


def _merge(ranges: list[tuple[int, int, int | None]]) -> list[tuple[int, int, int | None]]:
    """Join overlapping or touching ranges, keeping the larger shown count."""
    merged: list[tuple[int, int, int | None]] = []
    for start, end, shown in sorted(ranges, key=lambda item: (item[0], item[1])):
        if not merged or start > merged[-1][1] + 1:
            merged.append((start, end, shown))
            continue
        first, last_end, last_shown = merged[-1]
        joined_end = max(last_end, end)
        joined_shown = (
            None if last_shown is None or shown is None
            else min(max(last_shown, shown), joined_end - first + 1)
        )
        merged[-1] = (first, joined_end, joined_shown)
    return merged


def _in_view(raw: object, newest: int, dropped: list[dict]) -> list[list[int | None]]:
    if not isinstance(raw, list):
        dropped.append(_dropped("in_view", "not_list"))
        return []
    ranges = []
    for item in raw:
        parsed = _range(item, newest)
        if parsed is None:
            dropped.append(_dropped("in_view", "invalid_range"))
        else:
            ranges.append(parsed)
    merged = _merge(ranges)
    return [list(item) for item in merged]


def _first_unread(raw: object, newest: int, dropped: list[dict]) -> dict | None:
    if not isinstance(raw, dict):
        dropped.append(_dropped("first_unread", "invalid_seq"))
        return None
    seq = raw.get("seq")
    if not _is_int(seq) or not 1 <= seq <= newest:
        dropped.append(_dropped("first_unread", "invalid_seq"))
        return None
    return {"seq": seq, "truncated": raw.get("truncated") is True}


def comment_cid(input_order: int, index: int) -> str:
    """Return the committed cid for a zero-based raw comment index."""
    return format_cid(input_order, index + 1)


_PLACE = ("from_off", "to_off", "quote", "anchor_prefix", "anchor_suffix")


def _malformed(item: object, newest: int) -> str | None:
    """Why a submitted comment can't be read, before anything is looked up."""
    if not isinstance(item, dict):
        return "not_object"
    on_item = item.get("item") is not None
    if on_item and item.get("seq") is not None:
        return "two_targets"
    if on_item and not is_item_key(item["item"]):
        return "invalid_item"
    if not on_item and (not _is_int(item.get("seq")) or not 1 <= item["seq"] <= newest):
        return "invalid_seq"
    if (not _is_int(item.get("from_off")) or not _is_int(item.get("to_off"))
            or not 0 <= item["from_off"] < item["to_off"]):
        return "invalid_offsets"
    if not isinstance(item.get("id"), str) or not item["id"]:
        return "invalid_id"
    if any(not isinstance(item.get(key), str) for key in ("quote", "anchor_prefix", "anchor_suffix", "note")):
        return "invalid_string"
    if not item["quote"]:
        return "empty_quote"
    if on_item and max(len(item["anchor_prefix"]), len(item["anchor_suffix"])) > ITEM_SIDE_CHARS:
        return "side_too_long"
    return None


def _target(db: sqlite3.Connection, thread_id: str, item: dict) -> tuple[str, dict] | None:
    """What the comment is on, as stored: its target id and the fields that name it, or None when it is gone.

    A comment lives in the thread of what it marks; with none, it has no place to show. An item's
    title and whether it waits for the person are read here, never taken from the client.
    """
    if item.get("item") is not None:
        from plans.public import commented_item  # lazy: plans imports infra

        found = commented_item(item["item"], thread_id, db=db)
        return (item["item"], {
            "item": item["item"], "item_title": found.title, "item_waiting": found.waiting,
            # The person marked words that stood in more than one place: never search for them again.
            **({"place_not_unique": True} if item.get("place_not_unique") is True else {}),
        }) if found else None
    row = db.execute(
        f"SELECT id FROM messages WHERE thread_id=? AND seq=? AND role='assistant' AND {not_replaced_sql()}",
        (thread_id, item["seq"]),
    ).fetchone()
    return (str(row[0]), {"seq": item["seq"]}) if row else None


def _root_matches(db: sqlite3.Connection, thread_id: str, target_id: str, item: dict) -> bool:
    """Whether a reply names a first comment on the same target, at the same place."""
    root_sender, root_cid = item.get("root_user_message_id"), item.get("root_cid")
    if not isinstance(root_sender, str) or not root_sender or not isinstance(root_cid, str) or not root_cid:
        return False
    row = db.execute(
        "SELECT sender.metadata FROM chat_comments c "
        "JOIN messages sender ON sender.id=c.user_message_id AND sender.thread_id=c.thread_id "
        "WHERE c.thread_id=? AND c.user_message_id=? AND c.cid=? "
        "AND c.root_user_message_id IS NULL AND c.target_message_id=?",
        (thread_id, root_sender, root_cid, target_id),
    ).fetchone()
    try:
        original = next((c for c in json.loads(row[0] or '{}').get('reply_context', {}).get('comments', [])
                         if c.get('cid') == root_cid), None) if row else None
    except (ValueError, TypeError, AttributeError):
        return False
    return original is not None and all(item[key] == original.get(key) for key in _PLACE)


def _comments(db: sqlite3.Connection, thread_id: str, raw: object, newest: int, input_order: int, dropped: list[dict]) -> list[dict]:
    if not isinstance(raw, list):
        dropped.append(_dropped("comments", "not_list"))
        return []
    comments = []
    for index, item in enumerate(raw):
        reason = _malformed(item, newest)
        target = None if reason else _target(db, thread_id, item)
        if not reason and target is None:
            reason = "item_not_found" if item.get("item") is not None else "not_agent_message"
        is_reply = not reason and (item.get("root_user_message_id") is not None or item.get("root_cid") is not None)
        if target and is_reply and not _root_matches(db, thread_id, target[0], item):
            reason = "invalid_root"
        if reason or target is None:
            dropped.append(_dropped("comments", str(reason), index=index))
            continue
        # Admission holds the write transaction until input order is incremented.
        comment = {key: item[key] for key in ("id", *_PLACE, "note")} | target[1] | {"cid": comment_cid(input_order, index)}
        if is_reply:
            comment.update(root_user_message_id=item["root_user_message_id"], root_cid=item["root_cid"])
        comments.append(comment)
    return comments


def _possible_duplicate(value: Any, dropped: list[dict]) -> bool:
    """A Retry of comments whose delivery is uncertain: the agent may already have them."""
    if value is True:
        return True
    dropped.append(_dropped("possible_duplicate", "not_true"))
    return False


def validate_reply_context(
    db: sqlite3.Connection, thread_id: str, raw: object, *, dropped: list[dict] | None = None,
) -> dict | None:
    """Return the reply context to store for one new human message, or None.

    A field that fails is dropped on its own; counts by reason are logged.
    Nothing here raises into admission.
    """
    if raw is None:
        return None
    if dropped is None:
        dropped = []
    stored: dict[str, Any] = {}
    if not isinstance(raw, dict):
        dropped.append(_dropped("reply_context", "not_object"))
    else:
        newest = 0
        unreadable = None
        try:
            newest = int(db.execute(
                "SELECT COALESCE(MAX(seq),0) FROM messages WHERE thread_id=?",
                (thread_id,),
            ).fetchone()[0])
        except sqlite3.Error:
            unreadable = new_error_reference()
            logger.warning("reply context: thread seq range unreadable reference=%s", unreadable, exc_info=True)
        builders = (
            ("in_view", lambda value: _in_view(value, newest, dropped)),
            ("first_unread", lambda value: _first_unread(value, newest, dropped)),
            ("comments", lambda value: _comments(db, thread_id, value, newest, int(db.execute(
                "SELECT next_input_order FROM threads WHERE id=?", (thread_id,),
            ).fetchone()[0]), dropped)),
            ("possible_duplicate", lambda value: _possible_duplicate(value, dropped)),
        )
        for field, build in builders:
            if raw.get(field) is None:
                continue
            if unreadable:
                dropped.append(_dropped(field, "thread_unreadable", reference=unreadable))
                continue
            try:
                result = build(raw[field])
            except Exception:
                reference = new_error_reference()
                logger.warning("reply context: %s dropped reference=%s", field, reference, exc_info=True)
                dropped.append(_dropped(field, "validation_error", reference=reference))
                continue
            if result:
                stored[field] = result
        if "comments" in stored:
            # Only a stored row carrying comments has a quote and note to render; a row stored
            # before this stamp renders as it always did (core.reply_context).
            on_items = any("item" in comment for comment in stored["comments"])
            stored[REPLY_CONTEXT_RENDER_KEY] = REPLY_CONTEXT_RENDER_ITEMS if on_items else REPLY_CONTEXT_RENDER
    if dropped:
        counts = Counter(f'{item["field"]}:{item["reason"]}' for item in dropped)
        logger.info("reply context: thread=%s dropped=%s", thread_id, dict(sorted(counts.items())))
    return stored or None
