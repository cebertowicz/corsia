"""Build comment position frames on the live document's owning event loop."""
from __future__ import annotations

import logging
from typing import Any

from doceditor import comment_snapshots, comments, snapshot_reanchor, typed_places
from doceditor.comment_anchoring import attach_stopped_accepts, keep_acceptable, resolve_threads
from infra.database import get_db
from infra.db_async import run_in_db
from doceditor.live_text import clone, follow_spans, utf16_slice

log = logging.getLogger(__name__)


def _projected(live, fork) -> tuple[object | None, str | None, dict[str, tuple[int, int]]]:
    """The live document, its text and the ranges as they will be once ``fork``'s update has merged; none when nothing is tracked."""
    ranges = dict(live.ranges)
    if not ranges:
        return None, None, ranges
    projection = clone(live.doc.get_update())
    text = projection["text"]
    before = str(text)
    ids = list(ranges)
    opened = {index for index, identifier in enumerate(ids) if identifier in live.open_ends}
    def changed(event):
        nonlocal opened
        spans, opened = follow_spans(list(ranges.values()), before, event.delta, opened)
        ranges.update(zip(ids, spans))
    observer = text.observe(changed)
    try:
        projection.apply_update(fork.get_update())
    finally:
        text.unobserve(observer)
    return projection, str(text), ranges


def candidate_ranges(live, fork) -> dict[str, tuple[int, int]]:
    """Project the current ranges into exactly the candidate that will reach disk."""
    return _projected(live, fork)[2]


def candidate_places(live, fork) -> dict[str, Any]:
    """What a save records about its comments: their ranges in the candidate, and the last move each range shows."""
    return {"ranges": candidate_ranges(live, fork), "moves": dict(live.moves)}


async def outside_write_judgement(
        live, fork, artifact_id: str) -> tuple[Any, dict[str, tuple[int, int]], dict[str, int]] | None:
    """Where the comments an outside write rewrote belong, judged by the closed-page path, as of the merged candidate.

    An outside write (a shell, an editor) reaches an open page as one diff, and live following alone can leave a
    comment on other words: its ends sit on the edges of replaced text, so both move outward onto the new words.
    A closed page asks the stored version of each comment instead (``snapshot_reanchor.resolve_versioned``), and
    a comment whose words are gone there reads as text gone. This asks that same question for the comments whose
    own words the write changed, once, before the merge is announced: the place the closed path accepts, or a
    point where it refuses. Typing and tool edits never come through here, and a comment the write did not touch
    is not asked about.

    The places are in the text of the merged candidate (the returned document). A browser update is applied the
    moment it arrives and can land while the rows are read, so ``carried_places`` moves them to the text the page
    holds when they are used. A comment can be moved in that time too: the moves held before the rows were read
    come with the places, so a place judged for the old words is not used.
    """
    projection, text, ranges = _projected(live, fork)
    if text is None:
        return None
    now = live.text
    touched = {identifier for identifier, (start, end) in live.ranges.items()
               if start < end and utf16_slice(now, start, end) != utf16_slice(text, *ranges[identifier])}
    if not touched:
        return None
    held = dict(live.moves)
    rows, _, versions, typed = await run_in_db(_rows_and_versions, artifact_id)
    # A decided suggestion is never text gone on the closed path; where it can't be placed there it keeps its stored
    # offsets, which belong to an older text. So it is not asked and follows the diff, as before.
    asked = [row for row in rows if row["id"] in touched and not row["parent_id"] and not row["review"]
             and row.get("anchor_text") and not row.get("orphaned") and not row.get("decision")]
    if not asked:
        return None
    snapshot_reanchor.resolve_versioned(asked, text, versions=versions)
    typed_places.stand_in(asked, typed, text, versions)
    places = {row["id"]: ((row["from_off"], row["to_off"]) if not row.get("orphaned") else (ranges[row["id"]][0],) * 2)
              for row in asked}
    return projection, places, held


def carried_places(
        live, judgement: tuple[Any, dict[str, tuple[int, int]], dict[str, int]]) -> dict[str, tuple[int, int]] | None:
    """The judged places in the text the page holds now: the edits that reached it since the candidate was built move them.

    Synchronous, so nothing can change the text between this answer and its use. Nothing is returned when the page
    does not hold the candidate and exactly those edits. A comment moved since its place was judged is left out.
    """
    projection, places, held = judgement
    text = projection["text"]
    before = str(text)
    ids = list(places)
    spans = [places[identifier] for identifier in ids]
    def changed(event):
        nonlocal spans
        spans, _ = follow_spans(spans, before, event.delta, set())
    observer = text.observe(changed)
    try:
        projection.apply_update(live.doc.get_update(projection.get_state()))
    finally:
        text.unobserve(observer)
    if str(text) != live.text:
        log.warning("The page changed differently while comments were judged against an outside write; they follow its diff")
        return None
    return {identifier: span for identifier, span in zip(ids, spans)
            if identifier in live.ranges and live.moves.get(identifier, 0) == held.get(identifier, 0)}


async def judge_outside_write(live, fork, artifact_id: str | None):
    """``outside_write_judgement`` that never refuses the import: without an answer the live ranges follow the diff, as they did before.

    Returns the judgement, or None, and whether the judgement *failed*: the one case that is a fallback.
    Nothing to judge, and a document with no id to ask about, are not failures.
    """
    if not artifact_id:
        return None, False
    try:
        return await outside_write_judgement(live, fork, artifact_id), False
    except Exception:
        log.warning("Could not judge comments against an outside write; they follow its diff", exc_info=True)
        return None, True


def settle_places(live, judgement) -> bool:
    """Replace the live range of each judged comment with its place in the text now held: the span the closed path accepts, or a point where it refuses.

    Returns whether the comments ended up following the diff because the judgement could not be used.
    """
    if judgement is None:
        return False
    try:
        places = carried_places(live, judgement)
    except Exception:
        log.warning("Could not place comments after an outside write; they follow its diff", exc_info=True)
        return True
    if places is None:
        return True
    for identifier, (start, end) in places.items():
        try:
            live.track_range(identifier, start, end)
        except ValueError:
            log.warning("A comment's place after an outside write is outside the document: %s", identifier)
    return False


async def follow_move(live, row: dict[str, Any], count: int) -> None:
    """Follow a comment at the place its ``count``-th move gave it, not the one it was moved from.

    Every read and save prefers the tracked range to the stored row, so the old range would undo the move. The
    place is looked up in the text held now, which may have changed since the move was checked. Where it isn't
    found, nothing is tracked and the comment reads as it would on a closed document. Two moves can arrive in the
    other order, and a read can take the new place first; there is then nothing left to follow.
    """
    if live.moves.get(row["id"], 0) >= count:
        return
    live.forget_range(row["id"])
    live.moves[row["id"]] = count
    placed = dict(row)
    resolve_threads([placed], live.text)
    if placed.get("anchor_text") and not placed.get("orphaned") and live.fits(placed["from_off"], placed["to_off"]):
        live.track_range(row["id"], placed["from_off"], placed["to_off"])


def _rows(artifact_id: str, db=None) -> tuple[list[dict[str, Any]], dict[str, int]]:
    connection = db or get_db()
    try:
        rows, moves = comments.list_with_moves(artifact_id, db=connection)
        attach_stopped_accepts(connection, rows)
        return rows, moves
    finally:
        if db is None:
            connection.close()


def _rows_and_versions(artifact_id: str):
    """Read rows, typed places and the versions of both consistently under SQLite write admission."""
    from infra.database import write_transaction
    with write_transaction(None, scope='comment_versions_read') as db:
        rows, moves = _rows(artifact_id, db)
        places = typed_places.read(db, artifact_id)
        versions = comment_snapshots.read_many(db, (row['snapshot_id'] for row in [*rows, *places.values()]
                                                    if row.get('snapshot_id') is not None))
        return rows, moves, versions, places


async def positions(entry, artifact_id: str, *, reload: bool = False) -> dict:
    """Resolve and capture ranges, digest and vector together without yielding.

    The rows are read off the loop, and a comment can be moved meanwhile. A row older than the range followed here
    leaves it alone; a row newer than it replaces it.
    """
    live = entry.live
    if reload:
        rows, moves, versions, places = await run_in_db(_rows_and_versions, artifact_id)
    else:
        rows, moves = await run_in_db(_rows, artifact_id)
    moved = {identifier for identifier, count in live.moves.items() if count > moves.get(identifier, 0)}
    for identifier, count in moves.items():
        if count > live.moves.get(identifier, 0):
            live.forget_range(identifier)
            live.moves[identifier] = count
    if reload:
        # These frames draw the cards, so a detached comment gets a nearby place for its
        # card. A list response leaves the stored offsets alone; that is what an agent reads.
        snapshot_reanchor.resolve_versioned(rows, live.text, versions=versions, detached_point=True)
        typed_places.stand_in(rows, places, live.text, versions)
    else:
        resolve_threads(rows, live.text, ranges=live.ranges)
    # A decided suggestion that lost its place keeps its last offsets, which a
    # later, shorter text can leave past the end; it then has no live place.
    placed = [row for row in rows
              if not row.get("orphaned") and row.get("anchor_text") and not row["parent_id"] and not row["review"]
              and (not row.get("decision") or live.fits(row["from_off"], row["to_off"]))]
    for row in placed:
        if row["id"] not in moved:
            live.track_range(row["id"], row["from_off"], row["to_off"])
    # An orphaned row keeps its collapsed live range for a later resolution; naming it would report a place.
    # A document opened afresh has no range for it, so its stored collapse point is tracked from here on, and
    # edits above it move it. Only a collapsed point is a place: a wider stale span would attach it to other text.
    for row in rows:
        if (row.get("orphaned") and row["id"] not in live.ranges.keys() | moved and row["from_off"] is not None
                and row["from_off"] == row["to_off"] and live.fits(row["from_off"], row["to_off"])):
            live.track_range(row["id"], row["from_off"], row["to_off"])
    # Only what is reported changes: the point the replaced text collapsed to stays tracked as a detached one.
    named = {row["id"] for row in placed} | keep_acceptable(rows, live.text)
    return {"ranges": [{"id": row["id"], "from_off": live.ranges[row["id"]][0],
                        "to_off": live.ranges[row["id"]][1]} for row in rows
                       if row["id"] in named and row["id"] in live.ranges],
            "states": [{"id": row["id"], "orphaned": bool(row.get("orphaned")),
                        "text_changed": bool(row.get("text_changed"))} for row in rows],
            "digest": live.digest, "vector": live.doc.get_state()}
