"""Where unread replies show in Activity: on the row of what they answer, or in Notifications.

A document under review, a task or a decision that has a row carries its count there. One that has
none gets a row in Notifications until its replies are read.
"""

from __future__ import annotations

from doceditor.activity_reply_rows import _agent
from infra.activity_queue_base import clip_title
from infra.item_comment_replies import ItemReplies, unread_replies
from plans import public


def _document_notifications(rows: list[dict], documents: list[dict], draft_reviews) -> list[dict]:
    """A reviewed document's replies ride on its review row; Approve ends the review and the next
    read lists the document in Notifications."""
    unread = {d['detail']['artifact_id']: d['detail']['unread'] for d in documents}
    reviewed = set()
    for row in rows:
        if (row['kind'] == 'review' or (row['kind'] == 'draft' and row['detail']['artifact_id'] in draft_reviews)) and row['detail']['artifact_id'] in unread:
            row['detail']['unread_replies'] = unread[row['detail']['artifact_id']]
            reviewed.add(row['detail']['artifact_id'])
    return [d for d in documents if d['detail']['artifact_id'] not in reviewed]


def _item_row(db, item: str, replies: ItemReplies) -> dict | None:
    """A closed item's row, shaped as a document's is; None for an item there is nothing left to open."""
    read = public.read_activity_item(item, db=db)
    if read is None:
        return None
    return {
        'renderer': 'replies', 'kind': 'replies', 'key': f'replies:{item}', 'external_id': f'replies:{item}',
        'title': clip_title(read['title']), 'raised_at': replies.latest_at, 'source': read['source'], 'open': None,
        'detail': {'item': item, 'unread': replies.unread, 'latest_answer_id': replies.latest_answer_id,
                   'agents': [_agent(read['source'])]},
        'priority': 0,
    }


def place_replies(db, user_id: str, rows: list[dict], documents: list[dict], draft_reviews) -> list[dict]:
    """Put each unread count on its row in ``rows``; return the Notifications rows for the rest."""
    notifications = _document_notifications(rows, documents, draft_reviews)
    on_items = unread_replies(db, user_id)
    if not on_items:
        return notifications
    for row in rows:
        if replies := on_items.pop(row['key'], None):
            row['detail']['unread_replies'] = replies.unread
    return notifications + [closed for item, replies in on_items.items() if (closed := _item_row(db, item, replies))]
