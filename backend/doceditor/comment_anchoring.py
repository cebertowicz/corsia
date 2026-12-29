"""Read-time re-anchoring for document comment threads."""

from __future__ import annotations

import logging
import sqlite3

from doceditor import comments as store
from doceditor.doc_text import read_doc_text
from doceditor.quote_anchor import _cp_at_u16, anchor_context, reanchor, reanchor_edited

log = logging.getLogger(__name__)


def _anchored_quote(comment: dict) -> str:
    """The text a comment's place is found by.

    An accepted suggestion's replacement is what the document holds where its
    quote used to be, so that is what its place is found by.
    """
    if comment.get("decision") == "accepted" and comment.get("replacement"):
        return comment["replacement"]
    return comment["anchor_text"]


def _text_in_range(text: str, from16: int, to16: int) -> str:
    """The text between two UTF-16 offsets, or "" for a collapsed or invalid range."""
    start, end = _cp_at_u16(text, from16), _cp_at_u16(text, to16)
    return text[start:end] if start is not None and end is not None and end > start else ""


def _edited_place(comment: dict, text: str, tracked: tuple[int, int] | None) -> tuple[int, int] | None:
    """Where an open suggestion's text was edited, if its two ends still hold.

    Live, the range the document tracks; at rest, the stored offsets, which count
    only while the stored text around them still surrounds them. The text between
    must be non-empty: a suggestion whose text is all gone has no place left.
    """
    place: tuple[int, int]
    if tracked is not None:
        place = tracked
    else:
        from_off, to_off = comment.get("from_off"), comment.get("to_off")
        if from_off is None or to_off is None:
            return None
        prefix, suffix = comment.get("anchor_prefix") or "", comment.get("anchor_suffix") or ""
        start, end = _cp_at_u16(text, from_off), _cp_at_u16(text, to_off)
        if prefix and suffix:
            place = reanchor_edited(text, comment["anchor_text"], from16=from_off, to16=to_off,
                                    prefix=prefix, suffix=suffix)
            if place is None:
                return None
        elif (prefix or suffix) and start is not None and end is not None and (
            text[max(0, start - len(prefix)):start] == prefix and text[end:end + len(suffix)] == suffix
        ):
            place = (from_off, to_off)
        else:
            return None
    inside = _text_in_range(text, place[0], place[1])
    return place if inside and inside != comment["anchor_text"] else None


def _held(comment: dict, text: str, place: tuple[int, int] | None) -> bool:
    """Both stored context strings still surround ``place``."""
    if place is None:
        return False
    start, end = _cp_at_u16(text, place[0]), _cp_at_u16(text, place[1])
    if start is None or end is None:
        return False
    prefix, suffix = comment.get("anchor_prefix") or "", comment.get("anchor_suffix") or ""
    return text[max(0, start - len(prefix)):start] == prefix and text[end:end + len(suffix)] == suffix


def _resolve_place(comment: dict, text: str, quote: str, *, requote: bool) -> tuple[tuple[int, int] | None, str]:
    """The unchanged quote with both context strings wins; otherwise an edited range between them may stand in."""
    place = reanchor(text, quote, from16=comment["from_off"], to16=comment["to_off"],
                     prefix=comment.get("anchor_prefix"), suffix=comment.get("anchor_suffix"))
    if not requote or _held(comment, text, place):
        return place, quote
    edited = reanchor_edited(text, quote, from16=comment["from_off"], to16=comment["to_off"],
                             prefix=comment.get("anchor_prefix"), suffix=comment.get("anchor_suffix"))
    if edited is None:
        return place, quote
    return edited, _text_in_range(text, *edited)


def resolve_threads(threads: list[dict], text: str, *, ranges=None) -> list[dict]:
    """Resolve one text snapshot; callers choose when its offsets are persisted.

    A decided suggestion is never orphaned: its decision closed it, so losing
    its place keeps the offsets it has.

    A comment whose live range still holds text keeps its place when the text
    inside the range changes: the anchor is the range's two ends, and the text
    between them becomes its new quote. A collapsed range is resolved again from
    its stored context; if that fails, it remains orphaned. A suggestion's quote is the text it replaces, so it is
    never rewritten: an open suggestion edited inside keeps its place the same way,
    flagged ``text_changed``, and its Accept is refused as stale (the quote no
    longer matches).
    """
    updates: list[dict] = []
    for comment in threads:
        if comment["parent_id"] or comment["review"] or not comment["anchor_text"]:
            continue
        quote = _anchored_quote(comment)
        undecided = not comment.get("decision")
        resolved = (ranges or {}).get(comment["id"])
        collapsed = resolved if resolved is not None and resolved[0] == resolved[1] else None
        if collapsed is not None:
            resolved = None
        tracked = resolved is not None
        suggestion = comment.get("replacement") is not None
        if resolved is not None and undecided and not suggestion:
            quote = _text_in_range(text, resolved[0], resolved[1]) or quote
        if resolved is None:
            hint = {**comment, "from_off": collapsed[0], "to_off": collapsed[1]} if collapsed is not None else comment
            resolved, quote = _resolve_place(hint, text, quote, requote=undecided and not suggestion)
        edited = None
        if undecided and suggestion and (tracked or not _held(comment, text, resolved)):
            edited = _edited_place(comment, text, resolved if tracked else None)
        if edited is not None:
            inside = _text_in_range(text, edited[0], edited[1])
            context = anchor_context(text, *edited, inside)
            prior = (comment.get("from_off"), comment.get("to_off"),
                     comment.get("anchor_prefix"), comment.get("anchor_suffix"))
            comment.update(from_off=edited[0], to_off=edited[1], anchor_prefix=context[0],
                           anchor_suffix=context[1], orphaned=False, text_changed=True)
            if prior != (*edited, *context):
                updates.append({"id": comment["id"], "from_off": edited[0], "to_off": edited[1],
                                "anchor_prefix": context[0], "anchor_suffix": context[1]})
            continue
        if resolved is None:
            comment["orphaned"] = undecided
            if collapsed is not None:
                if (comment.get("from_off"), comment.get("to_off")) != collapsed:
                    updates.append({"id": comment["id"], "from_off": collapsed[0], "to_off": collapsed[1]})
                comment["from_off"], comment["to_off"] = collapsed
            continue
        from_off, to_off = resolved
        context = anchor_context(text, from_off, to_off, quote)
        if context is None:
            comment["orphaned"] = undecided
            # Preserve the tracked position when its text cannot validate the quote,
            # including a decided suggestion whose text has been edited.
            if comment["id"] in (ranges or {}):
                if (comment.get("from_off"), comment.get("to_off")) != resolved:
                    updates.append({"id": comment["id"], "from_off": from_off, "to_off": to_off})
                comment["from_off"], comment["to_off"] = resolved
            continue
        prefix, suffix = context
        prior = (comment.get("from_off"), comment.get("to_off"),
                 comment.get("anchor_prefix"), comment.get("anchor_suffix"))
        requoted = undecided and quote != comment["anchor_text"]
        comment.update(from_off=from_off, to_off=to_off, anchor_prefix=prefix,
                       anchor_suffix=suffix, orphaned=False)
        if requoted:
            comment["anchor_text"] = quote
        if prior != (from_off, to_off, prefix, suffix) or requoted:
            update = {"id": comment["id"], "from_off": from_off, "to_off": to_off,
                      "anchor_prefix": prefix, "anchor_suffix": suffix}
            if requoted:
                update["anchor_text"] = quote
            updates.append(update)
    return updates


def prepare_positions(artifact_id: str, text: str, db: sqlite3.Connection, *,
                      ranges=None) -> tuple[list[dict], set[str]]:
    """Prepare file-coordinate offsets before the publisher's DB-only transaction.

    Also the comments that have no place in ``text``, which is what the browser shows them as.
    """
    threads = store.list_for_artifact(artifact_id, db=db)
    updates = resolve_threads(threads, text, ranges=ranges)
    return updates, {comment["id"] for comment in threads if comment.get("orphaned")}


def attach_stopped_accepts(db: sqlite3.Connection, threads: list[dict]) -> None:
    """Give each open replacement the receipt of an accept that stopped before its decision was saved.

    Only rows left open with an event are looked up; there are normally none. An insertion's quote stays in the
    document, so it never reads as detached for this and is left out.
    """
    from doceditor.suggestion_history import attach_unfinished
    left = [row for row in threads
            if row.get("decision_event_id") and not row.get("decision") and not row.get("insert_after")]
    if left:
        attach_unfinished(db, left)


def keep_acceptable(threads: list[dict], text: str) -> set[str]:
    """Clear the flags that turn Accept off on a suggestion whose text a stopped accept already put in; returns their ids.

    The text it replaced is gone, so it would read as detached, and the accept that records it couldn't be pressed.
    """
    from doceditor.comment_actions import CommentActionError, already_applied
    kept: set[str] = set()
    for row in threads:
        if row.get("_unfinished_accept") and (row.get("orphaned") or row.get("text_changed")):
            try:
                if already_applied(row, text):
                    row.update(orphaned=False, text_changed=False)
                    kept.add(row["id"])
            except CommentActionError:
                pass  # Its quoted text is gone; the flags stay, and so does the refusal.
        row.pop("_unfinished_accept", None)
    return kept


def anchored_threads(artifact_id: str, path: str | None, db: sqlite3.Connection,
                     *, text: str | None = None, persist: bool = True) -> tuple[list[dict], bool]:
    """Return threads anchored to current text, without making a read fragile.

    A failed text read leaves persisted offsets alone and reports that anchoring
    was skipped. A failed offset/context write also leaves the computed response
    valid; the next read retries persistence.
    """
    from doceditor import comment_snapshots, snapshot_reanchor, typed_places

    supplied_text = text
    for _attempt in range(3):
        threads, moves = store.list_with_moves(artifact_id, db=db)
        current_text, ranges, save = supplied_text, None, persist
        if current_text is None and path:
            from pathlib import Path
            from doceditor.live_tools import find_live
            entry = find_live(Path(path))
            if entry is not None:
                # Read before the ranges, so a move they already show counts as shown.
                held = dict(entry.live.moves)
                current_text, ranges = entry.live.snapshot
                # A range older than the row's last move would put the comment back where it was.
                ranges = {identifier: span for identifier, span in ranges.items()
                          if moves.get(identifier, 0) <= held.get(identifier, 0)}
                save = False
        try:
            if current_text is None:
                current_text = read_doc_text(path)
        except (OSError, ValueError) as exc:
            log.info("document comment anchoring skipped for %s: %s", artifact_id, exc)
            return threads, False
        if ranges is not None:
            resolve_threads(threads, current_text, ranges=ranges)
            attach_stopped_accepts(db, threads)
            keep_acceptable(threads, current_text)
            return threads, True
        try:
            places = typed_places.read(db, artifact_id)
            versions = comment_snapshots.read_many(db, (row['snapshot_id'] for row in [*threads, *places.values()]
                                                        if row.get('snapshot_id') is not None))
            legacy, updates, invalid = snapshot_reanchor.resolve_versioned(threads, current_text, versions=versions)
            typed_places.stand_in(threads, places, current_text, versions)
        except LookupError:
            # A concurrent update may have collected the version after the row read.
            # Re-read the row; a persistent broken reference remains an error.
            if supplied_text is None and _attempt < 2:
                continue
            raise
        if save and (legacy or updates or invalid):
            try:
                snapshot_reanchor.persist_updates(db, artifact_id, current_text, updates, legacy_updates=legacy, invalid=invalid)
            except snapshot_reanchor.AnchorConflict:
                if supplied_text is None:
                    continue  # Refresh both rows and document text before retrying.
                break  # The caller owns supplied bytes; do not invent a newer version.
            except sqlite3.Error as exc:  # a list response must not fail after re-anchoring
                log.warning("document comment anchor persistence failed for %s: %s", artifact_id, exc)
        attach_stopped_accepts(db, threads)
        keep_acceptable(threads, current_text)
        return threads, True
    log.warning("document comment anchoring raced repeatedly for %s; next read will retry", artifact_id)
    return store.list_for_artifact(artifact_id, db=db), False
