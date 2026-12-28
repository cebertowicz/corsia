"""Which comments an agent is shown, and the refusal when it acts by id on one it is not.

An agent's comment list leaves out a Local only agent's words when the reader runs on a cloud model.
Every route that acts on a comment by id asks the same question here, so an id never reaches further
than the list does. ``reader`` names the model a run uses when that is not its thread's own.
"""

from __future__ import annotations

import json
from typing import Any

from doceditor.comment_action_errors import CommentActionError

NOT_SHOWN = '(not shown: this agent is Local only)'
#: The tools that ask it, and so are told the model a side or review run names for itself.
COMMENT_READER_TOOLS = frozenset({'doc_comments_list', 'doc_comment_create', 'doc_comment_update', 'corsia_api'})


def run_reader(params: dict[str, Any]) -> dict | None:
    """The model a side or review run names for itself; None when the thread's own model reads."""
    return {'model': params['_reader_model'], 'pending_model': None} if '_reader_model' in params else None


def withheld_authors(db, rows, recipient_id: str, *, reader: dict | None = None) -> set[str]:
    """Local only agent authors whose words this recipient may not read on the models it runs on."""
    from infra.local_only import reads_on_cloud

    authors = {str(row["author_thread_id"]) for row in rows
               if row["author_kind"] == "agent" and row["author_thread_id"]}
    if not authors:
        return set()
    rows = db.execute(
        'SELECT a.value AS author,t.id,t.local_only,t.project_id,p.cloud_models_off FROM json_each(?) a '
        'LEFT JOIN threads t ON t.id=a.value LEFT JOIN project_inference_policies p ON p.project_id=t.project_id',
        (json.dumps(list(authors)),),
    ).fetchall()
    withheld = {row['author'] for row in rows if row['id'] is None}
    local_only = {row['author'] for row in rows if row['id'] and (row['local_only'] or row['cloud_models_off'])}
    if local_only:
        recipient = db.execute('SELECT model,pending_model FROM threads WHERE id=?', (recipient_id,)).fetchone()
        if reads_on_cloud({**dict(recipient), **(reader or {})} if recipient else None, db=db):
            withheld |= local_only
    return withheld


def without_words(row: dict) -> dict:
    """A first comment kept only as the context of replies this reader is shown."""
    row = {**row, 'author': NOT_SHOWN, 'body': NOT_SHOWN}
    if row.get('replacement') is not None:
        row['replacement'] = NOT_SHOWN
    return row


def visible_comment_threads(db, threads: list[dict], recipient_id: str, *, reader: dict | None = None) -> list[dict]:
    """Filter Local-only comments after anchoring, retaining the context of visible replies."""
    rows = [item for root in threads for item in [root, *root.get('replies', [])]]
    withheld = withheld_authors(db, rows, recipient_id, reader=reader)
    visible = []
    for root in threads:
        replies = [reply for reply in root.get('replies', []) if reply.get('author_thread_id') not in withheld]
        if root.get('author_thread_id') in withheld:
            if not replies:
                continue
            root = without_words(root)
        visible.append({**root, 'replies': replies})
    return visible


def as_shown(db, comment: dict, agent_id: str, *, reader: dict | None = None, words: bool = False) -> dict:
    """The comment as this agent's list shows it; refused as not found when the list leaves it out.

    ``words`` is for deciding a suggestion: one listed only for its replies is refused too, because
    the agent is not shown the text it would accept or reject.
    """
    if not withheld_authors(db, [comment], agent_id, reader=reader):
        return comment
    if not words and not comment.get('parent_id'):
        replies = db.execute(
            'SELECT author_kind,author_thread_id FROM doc_comments WHERE parent_id=?', (comment['id'],)).fetchall()
        withheld = withheld_authors(db, replies, agent_id, reader=reader)
        if any(reply['author_thread_id'] not in withheld for reply in replies):
            return without_words(comment)
    raise CommentActionError('not_found', 'Comment not found')
