"""The words on a lead's page that can change while their ask's own marker stays the same.

A set-aside ask returns to Today when its marker changes (``plans.ask_place_sources``): a draft when its
agent saves it, a comment task when a comment arrives, a document's review when it is asked for again. What
the lead reads is wider: the draft as it is now, the person's own edits included, the comments still waiting,
and every open request on the document. So the version on such an ask's key covers those words too, and
``place`` refuses one whose words moved on after the lead read them.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import Any, Mapping

from connections.mail.email_document import parse_document
from doceditor.document_scope import revision
from doceditor.person_comment_attention import waiting
from plans.public import Withheld, open_asks_sql


@dataclass(frozen=True)
class LiveWords:
    """An ask's words as they read now; ``text`` is None for a draft that can't be opened or parsed."""

    text: str | None
    marker: str | None


def live_words(db, thread_id: str, rows: list[dict[str, Any]], asks: Mapping[str, Any]) -> dict[str, LiveWords]:
    """Those of ``rows`` whose words their marker doesn't cover, as this lead may read them."""
    found = {row['key']: _draft(row, asks[row['key']]) for row in rows if row['kind'] == 'draft' and row.get('open')}
    found.update({row['key']: LiveWords(None, asks[row['key']].marker)
                  for row in rows if row['kind'] == 'draft' and not row.get('open')})
    documents = {row['key']: artifact for row in rows
                 if row['kind'] == 'task' and (artifact := (row.get('detail') or {}).get('comment_artifact_id'))}
    if documents:
        said = _comments(db, thread_id, set(documents.values()))
        for key, artifact in documents.items():
            comments = ' / '.join(said.get(artifact, []))
            found[key] = LiveWords(comments, json.dumps([asks[key].marker, comments]))
    reviews = {row['key']: row['detail']['artifact_id'] for row in rows if row['kind'] == 'review'}
    if reviews:
        asked = _requests(db, thread_id, list(reviews.values()))
        for key, artifact in reviews.items():
            reasons, marker = asked.get(artifact, []), asks[key].marker
            # The marker is the newest request, whose words never change; only older ones beside it can.
            found[key] = LiveWords(' / '.join(reasons), json.dumps([marker, *reasons]) if len(reasons) > 1 else marker)
    return found


def shown_version(ask, live: LiveWords | None) -> str | None:
    """The version on the ask's key: its marker's, or its live words' where it has them.

    A draft that still reads as its agent saved it, or a document asked about once, has the same version either way.
    """
    return (ask if live is None else replace(ask, marker=live.marker)).version


def version_now(db, thread_id: str, row: dict[str, Any], ask) -> str | None:
    """The version ``row``'s key would show if its page were read now; None for a draft that can't be read."""
    live = live_words(db, thread_id, [row], {row['key']: ask}).get(row['key'])
    return None if live is not None and live.text is None else shown_version(ask, live)


def _draft(row: dict[str, Any], ask) -> LiveWords:
    from tools.action_gate import _read_bytes

    raw = _read_bytes(row['open']['path'])
    if raw is None:
        return LiveWords(None, ask.marker)
    try:
        parsed = parse_document(raw.decode('utf-8'))
    except (UnicodeError, ValueError):
        parsed = None
    return LiveWords(parsed['body'] if parsed else None, revision(raw))


def _comments(db, thread_id: str, artifact_ids: set[str]) -> dict[str, list[str]]:
    """What each document's comments still waiting on the person say, newest first."""
    rows = waiting(db, artifact_ids, db.execute('SELECT user_id FROM threads WHERE id=?', (thread_id,)).fetchone()[0])
    withheld = Withheld(thread_id, db=db).chats(row['author_thread_id'] for row in rows)
    said: dict[str, list[str]] = {}
    for row in rows:
        words = withheld.get(str(row['author_thread_id'])) or _comment(row)
        if words:
            said.setdefault(str(row['artifact_id']), []).append(words)
    return said


def _requests(db, thread_id: str, documents: list[str]) -> dict[str, list[str]]:
    """What each document's open review requests ask, newest first, whole: a row's title is cut.

    A row is judged by the chat that asked last, so an older request this lead may not read is
    judged here, and says why its words are missing.
    """
    said: dict[str, list[str]] = {}
    holds = db.execute(
        open_asks_sql('l.artifact_id, h.reason, p.owner_kind, p.owner_id', by='all')
        + ' AND l.artifact_id IN (SELECT value FROM json_each(?)) ORDER BY h.created_at DESC, h.id DESC',
        (json.dumps(documents),),
    ).fetchall()
    withheld = Withheld(thread_id, db=db)
    withheld.chats(hold['owner_id'] for hold in holds if hold['owner_kind'] == 'thread')  # all in one read
    for hold in holds:
        asked = said.setdefault(str(hold['artifact_id']), [])
        reason = withheld.owner(hold['owner_kind'], hold['owner_id']) or hold['reason']
        if reason and reason not in asked:
            asked.append(reason)
    return said


def _comment(row) -> str:
    if row['replacement'] is None:
        return row['body']
    label = 'Suggested insertion after the quote' if row['insert_after'] else 'Suggested replacement'
    return ' '.join(filter(None, (row['body'], f"{label}: {row['replacement']}")))
