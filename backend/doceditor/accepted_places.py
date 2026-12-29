"""Keep comments on their own words while suggestions are accepted in a file nobody has open.

An open page moves every comment through each edit. In a closed file a stored place is only as new as the last
time the comments were listed, and finding the words again from a comparison of the two texts can fail, or pick
the same words somewhere else. An accept knows exactly what it changes, so it brings the places up to date first
and moves them through its own edit afterwards.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Sequence
from typing import Any

from doceditor import comment_snapshots, health_records, live_text, snapshot_reanchor, snapshot_showing
from doceditor.comment_anchoring import anchored_threads
from doceditor.quote_anchor import _cp_at_u16, anchor_context
from infra.database import get_db, write_transaction

log = logging.getLogger(__name__)

# One accepted change: the code-point range it replaces in the text before it, and the new words.
Change = tuple[int, int, str]
_PLACE_FIELDS = ("from_off", "to_off", "anchor_prefix", "anchor_suffix", "orphaned", "text_changed")


def _stored(ids: list[str], db: sqlite3.Connection) -> dict[str, tuple[tuple[int, int], str]]:
    """Each comment's stored place and the text that place belongs to, read in one statement so they match.

    A comment from before texts were kept has none and is left out.
    """
    return {row[0]: ((row[1], row[2]), row[3].decode("utf-8")) for row in db.execute(
        "SELECT c.id, c.from_off, c.to_off, s.text FROM doc_comments c JOIN doc_comment_snapshots s ON s.id=c.snapshot_id "
        "WHERE c.id IN (SELECT value FROM json_each(?))", (json.dumps(ids),))}


def bring_up_to_date(artifact_id: str, rows: list[dict[str, Any]], text: str) -> None:
    """Store every comment's place in ``text``, as listing them does, and give it to ``rows`` and their siblings."""
    targets = [target for row in rows for target in (row, *row.get("_accepted_insertions", ()))]
    ids = list({target["id"] for target in targets})
    db = get_db()
    try:
        before = _stored(ids, db)
        placed = {row["id"]: row for row in anchored_threads(artifact_id, None, db, text=text)[0]}
        after = _stored(ids, db)
    finally:
        db.close()
    for target in targets:
        identifier = target["id"]
        found = placed.get(identifier)
        if found is None:
            continue
        target.update({field: found.get(field) for field in _PLACE_FIELDS})
        # A listing never calls a decided suggestion lost; its place then still belongs to the older text.
        lost = bool(found.get("orphaned") or (found.get("decision") and identifier in after and after[identifier][1] != text))
        if lost and identifier in before:
            span, older = before[identifier]
            place = snapshot_showing.place_on_untouched_line(older, text, span)
            if place is not None:
                target["from_off"], target["to_off"] = place
                lost = False
        target["orphaned"] = lost
        # The place is settled: the text around it has to name it, or the next search moves it again.
        context = None if lost else anchor_context(text, target["from_off"], target["to_off"], target["anchor_text"])
        if context is not None:
            target["anchor_prefix"], target["anchor_suffix"] = context
    # ``suggestion_span`` refuses exactly these.
    health_records.accepts_refused(artifact_id, [
        (row["id"], row["anchor_text"] in text) for row in rows if row.get("orphaned") or row.get("text_changed")])


def _steps(before: str, changes: Sequence[Change]) -> list[tuple[str, int]]:
    steps, position = [], 0
    for start, end, words in changes:
        steps += [("retain", live_text.utf16_length(before[position:start])),
                  ("delete", live_text.utf16_length(before[start:end])), ("insert", live_text.utf16_length(words))]
        position = end
    return [step for step in steps if step[1]]


def _words(text: str, span: tuple[int, int]) -> str | None:
    start, end = _cp_at_u16(text, span[0]), _cp_at_u16(text, span[1])
    return text[start:end] if start is not None and end is not None and end > start else None


def move_through(artifact_id: str, before: str, after: str, changes: Sequence[Change]) -> None:
    """Move the comments placed in ``before`` to the same words in ``after``, which is ``before`` with ``changes``.

    ``changes`` are in text order and don't overlap. A comment whose own words changed keeps the place it had, and
    the next listing judges it. The document is already written, so a failure here is logged: the next listing then
    finds the places by comparing the texts.
    """
    db = get_db()
    try:
        with write_transaction(db, scope="move_comments_through_accept") as connection:
            before_id = comment_snapshots.intern(connection, before)
            rows = [dict(row) for row in connection.execute(
                "SELECT * FROM doc_comments WHERE artifact_id=? AND snapshot_id=? AND parent_id IS NULL AND review=0",
                (artifact_id, before_id)).fetchall()]
            spans = [(row["from_off"], row["to_off"]) for row in rows]
            updates = []
            for row, old, new in zip(rows, spans, live_text.follow_steps(spans, _steps(before, changes))[0]):
                words = _words(before, old)
                if words is None or _words(after, new) != words:
                    continue
                prefix, suffix = anchor_context(after, *new) or ("", "")
                updates.append({
                    "id": row["id"], "from_off": new[0], "to_off": new[1], "anchor_prefix": prefix, "anchor_suffix": suffix,
                    "expected_snapshot_id": before_id,
                    "expected_anchor": tuple(row.get(field) for field in snapshot_reanchor._ANCHOR_FIELDS)})
            snapshot_reanchor.persist_updates(connection, artifact_id, after, updates)
            comment_snapshots.collect_candidates(connection, [before_id])
    except sqlite3.Error as exc:
        log.warning("comments were not moved through an accept in %s: %s", artifact_id, exc)
    finally:
        db.close()
