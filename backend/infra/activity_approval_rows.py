"""Project the person's waiting saved-login and saved-item fill approvals into Activity's task list.

A fill request lives in memory (``infra.saved_login_fills``) until the person decides it. Each waiting one is a
row of kind ``approval``, keyed ``approval:fill:<id>``, sourced from the thread that asked. A live grant is not a
row: it is no longer waiting on the person. The row leaves on the first read after the request is approved,
denied, or ended with its login or item, so nothing here keeps its own state.
"""
from __future__ import annotations

from infra import saved_login_fills
from infra.activity_queue_base import clip_title


def fill_title(fill: dict) -> str:
    """The site first, so a clipped title keeps the part a lookalike cannot fake; the agent is in the row's meta line.

    A login: "On <domain>, sign in as <username>". An item: "On <domain>, fill in <item label>".
    """
    site = fill['domain'] or fill['site']
    if fill['fill_kind'] == 'item':
        return clip_title(f"On {site}, fill in {fill['item_label']}")
    return clip_title(f"On {site}, sign in as {fill['username']}")


def approval_rows(db, user_id: str) -> list[dict]:
    """This person's waiting fill approvals, oldest first, each shaped as an Activity row."""
    waiting = [fill for fill in saved_login_fills.listed(user_id) if fill['state'] == saved_login_fills.AWAITING_USER]
    if not waiting:
        return []
    marks = ','.join('?' * len(waiting))
    threads = {
        row['id']: row for row in db.execute(
            f"""SELECT t.id, t.title, t.project_id, t.spawned_by, p.name AS project_name
                  FROM threads t LEFT JOIN projects p ON p.id=t.project_id
                 WHERE t.user_id=? AND t.id IN ({marks})""",
            (user_id, *(fill['thread_id'] for fill in waiting)),
        )
    }
    rows = []
    for fill in waiting:
        thread = threads.get(fill['thread_id'])
        if thread is None:
            continue
        rows.append({
            'key': f"approval:fill:{fill['id']}", 'external_id': fill['id'],
            'renderer': 'approval', 'kind': 'approval', 'title': fill_title(fill),
            'raised_at': fill['created_at'],
            'source': {'thread_id': thread['id'], 'thread_label': thread['title'] or 'Untitled thread',
                       'project_id': thread['project_id'], 'project_label': thread['project_name'],
                       'parent_reviewed': thread['spawned_by'] is not None},
            'open': None, 'detail': fill, 'priority': 0,
        })
    return rows
