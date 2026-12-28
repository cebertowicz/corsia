"""Where a comment sits once people typed over the words it was made on.

The comment's own row keeps the words it was made on, and wherever those can be placed they win. The place on the
typed words is kept beside the row, measured against its own stored version, and is used only when the comment's own
words are gone. Typing the original words back, or undoing, therefore finds the comment as if nothing had happened.
"""
from __future__ import annotations

import json

from doceditor import comment_snapshots, snapshot_reanchor
from doceditor.comment_anchoring import _text_in_range
from doceditor.live_text import removed_lengths
from doceditor.quote_anchor import anchor_context

_FIELDS = ('snapshot_id', 'from_off', 'to_off', 'anchor_text', 'anchor_prefix', 'anchor_suffix')
_SHOWN = _FIELDS[1:]


def read(db, artifact_id: str) -> dict[str, dict]:
    """The typed place of each of this document's comments that has one."""
    return {row[0]: dict(zip(_FIELDS, row[1:])) for row in db.execute(
        f"SELECT p.comment_id, {', '.join(f'p.{field}' for field in _FIELDS)} FROM doc_comments c "
        'JOIN doc_comment_typed_places p ON p.comment_id=c.id WHERE c.artifact_id=?', (artifact_id,))}


def _resolved(rows: list[dict], places: dict[str, dict], text: str, versions) -> dict[str, dict]:
    """Each row placed from its typed place by the stored-version rule; a row that rule refuses is left out."""
    asked = [{**row, **places[row['id']], 'orphaned': False} for row in rows]
    if asked:
        snapshot_reanchor.resolve_versioned(asked, text, versions=versions)
    return {row['id']: row for row in asked if not row.get('orphaned')}


def stand_in(rows: list[dict], places: dict[str, dict], text: str, versions) -> None:
    """Show each comment whose own words are gone on the words typed over them, where those are still there."""
    lost = [row for row in rows if row.get('orphaned') and row['id'] in places]
    found = _resolved(lost, places, text, versions)
    for row in lost:
        if row['id'] in found:
            row.update({field: found[row['id']][field] for field in _SHOWN}, orphaned=False)


def after_save(publication, state: bytes | None, lost: list[dict], places: dict[str, dict], before: str, after: str,
               versions) -> dict[str, dict]:
    """The typed places this save gives the comments whose own words it leaves without a place.

    The text alone cannot tell typing over a highlight from an agent's or another program's rewrite, whose comment is
    gone. So only a save of typing takes the place from the open page's live range, and only when that range holds more
    than blank space and either the comment already sat on typed words, or its own words were placed until this save
    and the typing deleted all of them or none (a save can land part way through the new words). Between the two, the
    stored-version rule has already said most of its words are gone. Any other write moves a typed place only where
    that rule places it. A comment left out keeps whatever typed place it had. A suggestion's words are what it
    replaces, so it never takes new ones.
    """
    lost = [row for row in lost if row.get('replacement') is None]
    had = [row for row in lost if row['id'] in places]
    if not publication.typed:
        return {identifier: {field: row[field] for field in _SHOWN}
                for identifier, row in _resolved(had, places, after, versions).items()}
    ranges = publication.ranges or {}
    held = {row['id']: _text_in_range(after, *ranges[row['id']]) for row in lost if row['id'] in ranges}
    lost = [row for row in lost if held.get(row['id'], '').strip()]
    kept = set(_resolved([row for row in lost if row['id'] in places], places, before, versions))
    if state is not None:
        own = [dict(row) for row in lost if row['id'] not in kept]
        snapshot_reanchor.resolve_versioned(own, before, versions=versions)
        own = [row for row in own if not row.get('orphaned')]
        if own:
            removed = removed_lengths(publication.prior_mirror, state, [(row['from_off'], row['to_off']) for row in own])
            kept |= {row['id'] for row, length in zip(own, removed) if length in (0, row['to_off'] - row['from_off'])}
    result = {}
    for identifier in kept:
        start, end = ranges[identifier]
        context = anchor_context(after, start, end, held[identifier])
        if context is not None:
            result[identifier] = dict(zip(_SHOWN, (start, end, held[identifier], *context)))
    return result


def save(db, places: dict[str, dict], text: str) -> None:
    """Keep these typed places, measured against ``text``, inside the caller's transaction."""
    if not places:
        return
    replaced = _versions_of(db, places)
    snapshot_id = comment_snapshots.intern(db, text)
    db.executemany(
        f"INSERT OR REPLACE INTO doc_comment_typed_places (comment_id, {', '.join(_FIELDS)}) VALUES (?,?,?,?,?,?,?)",
        [(identifier, snapshot_id, *(place[field] for field in _SHOWN)) for identifier, place in places.items()])
    comment_snapshots.collect_candidates(db, replaced)


def drop(db, comment_ids) -> None:
    """Forget the typed places of comments placed by their own words again, or moved by someone."""
    ids = list(comment_ids)
    if not ids:
        return
    replaced = _versions_of(db, ids)
    if replaced:
        db.executemany('DELETE FROM doc_comment_typed_places WHERE comment_id=?', [(identifier,) for identifier in ids])
        comment_snapshots.collect_candidates(db, replaced)


def _versions_of(db, comment_ids) -> list[int]:
    return [row[0] for row in db.execute(
        'SELECT snapshot_id FROM doc_comment_typed_places WHERE comment_id IN (SELECT value FROM json_each(?))',
        (json.dumps(list(comment_ids)),))]
