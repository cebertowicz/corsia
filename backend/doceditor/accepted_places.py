"""Keep comments on their own words while suggestions are accepted in a file nobody has open.

An open page moves every comment through each edit. In a closed file a stored place is only as new as the last
time the comments were listed, and finding the words again from a comparison of the two texts can fail, or pick
the same words somewhere else. An accept knows exactly what it changes, so that decides instead:

1. ``bring_up_to_date`` places the comments in the text the accept is about to change.
2. ``through`` works out, before the document is written, where the accept puts each of them.
3. ``Moves.store`` keeps those places in the transaction that records the decision. It replaces what a listing
   concluded from the texts alone if one ran in between.

Undoing an accept puts the others back by the same changes, turned round (``back_through``).

A suggestion whose words an accept, an undo or a redo changed is taken: it keeps an empty place in the version it was
made on (``comment_snapshots.taken_out``), and the accept's receipt names it. The same text can come back made of other
words, so only the opposite step (``give_back``) or moving the suggestion by hand gives it words to change again.
An undo that finds its text already in the file can't know whose words they are, and gives none back. For the same
reason ``suggestion_history_actions`` runs a step only as the exact reverse of its receipt's last one: newest accept
first, and a redo on the same places.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from doceditor import comment_snapshots, comments, health_records, live_text, snapshot_reanchor, snapshot_showing
from doceditor.comment_anchoring import anchored_threads
from doceditor.quote_anchor import anchor_context
from infra.database import get_db

# One accepted change: the code-point range it replaces in the text before it, the new words, and its suggestion.
Change = tuple[int, int, str, str]
# What the receipt keeps for each accepted suggestion: ``at``, the range it replaced in the text before the accept and
# the length of its words; ``own``, where it stood itself (an insertion stands on the words it follows); and ``took``,
# the suggestions its last step (accept, undo or redo) took. ``own`` and ``took`` come with how often each suggestion
# had been moved by hand.
Receipt = Mapping[str, Mapping[str, Any]]
_PLACE_FIELDS = ("from_off", "to_off", "anchor_prefix", "anchor_suffix", "orphaned", "text_changed")


def _stored(ids: list[str], db: sqlite3.Connection) -> dict[str, tuple[tuple[int, int], int]]:
    """Each comment's stored place and the version it belongs to. One from before versions were kept is left out."""
    return {row[0]: ((row[1], row[2]), row[3]) for row in db.execute(
        "SELECT id, from_off, to_off, snapshot_id FROM doc_comments "
        "WHERE snapshot_id IS NOT NULL AND id IN (SELECT value FROM json_each(?))", (json.dumps(ids),))}


def _stored_with_versions(ids: list[str], db: sqlite3.Connection) -> tuple[
        dict[str, tuple[tuple[int, int], int]], dict[int, str]]:
    """``_stored``, and the text of each version it names, once.

    One statement: a listing elsewhere can move a comment and collect its version between two.
    """
    places, versions = {}, {}
    for identifier, start, end, version, text in db.execute(
            "WITH stored AS (SELECT id, from_off, to_off, snapshot_id FROM doc_comments "
            "WHERE snapshot_id IS NOT NULL AND id IN (SELECT value FROM json_each(?))) "
            "SELECT id, from_off, to_off, snapshot_id, NULL FROM stored UNION ALL "
            "SELECT NULL, NULL, NULL, id, text FROM doc_comment_snapshots WHERE id IN (SELECT snapshot_id FROM stored)",
            (json.dumps(ids),)):
        if identifier is None:
            versions[version] = text.decode("utf-8")
        else:
            places[identifier] = ((start, end), version)
    return places, versions


def bring_up_to_date(artifact_id: str, rows: list[dict[str, Any]], text: str, *, accepting: bool = True) -> None:
    """Store every comment's place in ``text``, as listing them does, and give it to ``rows`` and their siblings.

    ``accepting`` says a row without a place is an accept that will be refused, which is counted.
    """
    targets = [target for row in rows for target in (row, *row.get("_accepted_insertions", ()))]
    ids = list({target["id"] for target in targets})
    db = get_db()
    try:
        before, versions = _stored_with_versions(ids, db)
        placed = {row["id"]: row for row in anchored_threads(artifact_id, None, db, text=text)[0]}
        # A comment from before versions were kept now stands where the listing found it, so that place gets this version.
        # The write would do that too, but only after ``through`` has read which comments to carry. A lost one gets none.
        comment_snapshots.adopt_before_write(None, before=text, artifact_id=artifact_id, eligible={
            identifier for identifier, row in placed.items() if not row.get("orphaned")})
        after = _stored(ids, db)
        current = comment_snapshots.find(db, text)
    finally:
        db.close()
    for target in targets:
        identifier = target["id"]
        found = placed.get(identifier)
        if found is None:
            continue
        target.update({field: found.get(field) for field in _PLACE_FIELDS})
        # A listing never calls a decided suggestion lost; its place then still belongs to the older text.
        lost = bool(found.get("orphaned") or (found.get("decision") and identifier in after and after[identifier][1] != current))
        if lost and identifier in before:
            span, version = before[identifier]
            place = snapshot_showing.place_on_untouched_line(versions[version], text, span)
            if place is not None:
                target["from_off"], target["to_off"] = place
                lost = False
        target["orphaned"] = lost
        # The place is settled: the text around it has to name it, or the next search moves it again.
        context = None if lost else anchor_context(text, target["from_off"], target["to_off"], target["anchor_text"])
        if context is not None:
            target["anchor_prefix"], target["anchor_suffix"] = context
    if not accepting:
        return
    # ``suggestion_span`` refuses exactly these.
    health_records.accepts_refused(artifact_id, [
        (row["id"], row["anchor_text"] in text) for row in rows if row.get("orphaned") or row.get("text_changed")])


def _steps(before: str, changes: Sequence[Change]) -> list[tuple[str, int]]:
    steps, position = [], 0
    for start, end, words, _identifier in changes:
        steps += [("retain", live_text.utf16_length(before[position:start])),
                  ("delete", live_text.utf16_length(before[start:end])), ("insert", live_text.utf16_length(words))]
        position = end
    return [step for step in steps if step[1]]


def _words(index: snapshot_showing.TextIndex, span: tuple[int, int]) -> str:
    start, end = index.cp_at_u16(span[0]), index.cp_at_u16(span[1])
    return index.text[start:end] if start is not None and end is not None else ""


@dataclass(frozen=True)
class Moves:
    """Where one accept puts the comments that were placed in the text it changed.

    ``kept`` are places in ``after``. ``taken`` are the suggestions whose words the accept changed, each an empty
    place in ``before``; ``receipt`` says which accepted suggestion took each, and where. ``seen`` is how often a
    person or agent had moved each comment: a later move wins.
    """
    before: str
    after: str
    kept: tuple[dict[str, Any], ...]
    taken: tuple[dict[str, Any], ...]
    receipt: Receipt
    seen: dict[str, int]

    def hashes(self) -> tuple[str, str]:
        """What the receipt knows the text before and after the accept by."""
        return hashlib.sha256(self.before.encode()).hexdigest(), hashlib.sha256(self.after.encode()).hexdigest()

    def store(self, connection: sqlite3.Connection, artifact_id: str) -> None:
        """Keep these places, inside the transaction that records the decision."""
        if not self.seen:
            return
        before_id, after_id = (comment_snapshots.intern(connection, text) for text in (self.before, self.after))
        # Since the places were worked out, a listing can only have moved a comment from the one text to the other.
        rows = {row["id"]: row for row in connection.execute(
            "SELECT * FROM doc_comments WHERE artifact_id=? AND id IN (SELECT value FROM json_each(?))",
            (artifact_id, json.dumps(list(self.seen)))).fetchall()
            if row["snapshot_id"] in (before_id, after_id) and row["anchor_moves"] == self.seen[row["id"]]}
        snapshot_reanchor.persist_updates(connection, artifact_id, self.after, [
            {**place, "expected_snapshot_id": rows[place["id"]]["snapshot_id"],
             "expected_anchor": tuple(rows[place["id"]][field] for field in snapshot_reanchor._ANCHOR_FIELDS)}
            for place in self.kept if place["id"] in rows])
        taken = [place for place in self.taken if place["id"] in rows]
        comments.update_positions(artifact_id, taken, db=connection)
        connection.executemany("UPDATE doc_comments SET snapshot_id=? WHERE id=?",
                               [(before_id, place["id"]) for place in taken])
        comment_snapshots.collect_candidates(connection, [before_id, after_id])


def through(artifact_id: str, before: str, after: str, changes: Sequence[Change]) -> Moves:
    """Where the comments placed in ``before`` belong in ``after``, which is ``before`` with ``changes``.

    ``changes`` are in text order and don't overlap, and their suggestions' words are theirs to take (an accepted
    insertion keeps its words, and later ones go after it). Any other suggestion a change touches, even in part, is
    ``taken``: the same words, there or elsewhere, are not the ones it was made on. A plain comment whose words
    changed keeps the place it had, and the next listing judges it.
    """
    db = get_db()
    try:
        version = comment_snapshots.find(db, before)
        rows = [] if version is None else [dict(row) for row in db.execute(
            "SELECT * FROM doc_comments WHERE artifact_id=? AND snapshot_id=? AND parent_id IS NULL AND review=0 "
            "AND from_off < to_off", (artifact_id, version)).fetchall()]
    finally:
        db.close()
    spans = [(row["from_off"], row["to_off"]) for row in rows]
    old_index, new_index = snapshot_showing.TextIndex(before), snapshot_showing.TextIndex(after)
    accepted: dict[str, dict[str, Any]] = {
        identifier: {"at": [start, end, len(words)], "took": {}} for start, end, words, identifier in changes}
    kept, taken = [], []
    for row, old, new in zip(rows, spans, live_text.follow_steps(spans, _steps(before, changes))[0]):
        words = _words(old_index, old)
        if not words:
            continue  # A stored place that can't be read in its own version: the next listing judges it.
        start, end = old_index.cp_at_u16(old[0]), old_index.cp_at_u16(old[1])
        if row["id"] in accepted:
            accepted[row["id"]]["own"] = [old[0], row["anchor_moves"]]
        taker = next((identifier for first, last, _words, identifier in changes if first < end and last > start), None)
        if (taker is not None and row["replacement"] is not None and row["decision"] != "accepted"
                and row["id"] not in accepted):
            taken.append({"id": row["id"], "from_off": old[0], "to_off": old[0], "anchor_text": row["anchor_text"],
                          "anchor_prefix": row["anchor_prefix"], "anchor_suffix": row["anchor_suffix"]})
            accepted[taker]["took"][row["id"]] = row["anchor_moves"]
        elif _words(new_index, new) == words:
            prefix, suffix = anchor_context(after, *new) or ("", "")
            kept.append({"id": row["id"], "from_off": new[0], "to_off": new[1], "anchor_text": row["anchor_text"],
                         "anchor_prefix": prefix, "anchor_suffix": suffix})
    moved = {place["id"] for place in (*kept, *taken)}
    return Moves(before, after, tuple(kept), tuple(taken), accepted,
                 {row["id"]: row["anchor_moves"] for row in rows if row["id"] in moved})


def back_through(artifact_id: str, before: str, after: str, receipt: Receipt) -> Moves | None:
    """Where undoing an accept puts the comments placed in ``after``: where they were, or moved with the text.

    Comparing the texts can't say which of two equal words came back. A receipt from before ``at`` was kept can't either.
    A suggestion on words the accept put in is taken by the undo, and a redo gives it back.
    """
    if not all("at" in fields for fields in receipt.values()):
        return None
    changes, shift = [], 0
    for (start, end, length), identifier in sorted((fields["at"], identifier) for identifier, fields in receipt.items()):
        changes.append((start + shift, start + shift + length, before[start:end], identifier))
        shift += length - (end - start)
    moves = through(artifact_id, after, before, changes)
    return replace(moves, receipt={
        identifier: {**fields, "took": moves.receipt[identifier]["took"]} for identifier, fields in receipt.items()})


def give_back(connection: sqlite3.Connection, artifact_id: str, text: str, receipt: Receipt, *, undone: bool,
              wrote: bool = True) -> None:
    """Give the suggestions an accept's last step took their words, now that the opposite step has put ``text`` back.

    An undo (``undone``) also puts the suggestions it takes back where they stood. Their own rows can't say where: while
    accepted, a listing may have moved one to the same words elsewhere. If the undo found ``text`` already in the file
    (not ``wrote``), it may be made of other words, so nothing gets its words back. One moved by hand since is no
    longer that accept's to place.
    """
    own = {identifier: fields["own"] for identifier, fields in receipt.items() if undone and "own" in fields}
    took = {identifier: moves for fields in receipt.values() for identifier, moves in fields.get("took", {}).items()}
    version = comment_snapshots.intern(connection, text)
    rows = [dict(row) for row in connection.execute(
        "SELECT * FROM doc_comments WHERE artifact_id=? AND id IN (SELECT value FROM json_each(?))",
        (artifact_id, json.dumps([*own, *took]))).fetchall()]
    updates = []
    for row in rows:
        still_taken = wrote and row["snapshot_id"] == version and comment_snapshots.taken_out(row)
        start, moves = own.get(row["id"]) or (row["from_off"], took.get(row["id"]))
        if row["anchor_moves"] != moves or not (row["id"] in own or still_taken):
            continue
        end = comment_snapshots.end_before_taken({**row, "from_off": start})
        prefix, suffix = anchor_context(text, start, end, row["anchor_text"]) or ("", "")
        updates.append({"id": row["id"], "from_off": start, "to_off": end if wrote else start,
                        "anchor_prefix": prefix, "anchor_suffix": suffix})
    comments.update_positions(artifact_id, updates, db=connection)
    connection.executemany("UPDATE doc_comments SET snapshot_id=? WHERE id=?", [(version, row["id"]) for row in updates])
    comment_snapshots.collect_candidates(connection, [version, *(row["snapshot_id"] for row in rows)])
