"""The coordinating agent's read and replacement of an Activity order, and its moves of single asks."""
from __future__ import annotations

import asyncio
import json
import weakref
from datetime import datetime, timezone
from typing import Any

from loguru import logger
from infra.database import get_db, write_transaction
from infra.product_events import emit_product_event
from infra.db_async import run_in_db
from infra.activity_rank_scope import ranker_for
from infra.activity_ranking import REASON_MAX_CHARS, replace_ranks, validate_order
from plans.public import (
    account_read_snapshot, ask_arrivals, ask_place, ask_review, read_asks, withhold_for_activity,
)
from prompts.ask_review import CONTINUE_ARRIVALS, CONTINUE_REVIEW
from tools.attention_arrivals import read_arrivals
from tools.attention_live_words import live_words, shown_version
from tools.attention_place import PLACES, place, split_version
from tools.attention_review import read_review, set_refusal, unread
from tools.base import Tool
from tools.delegation import _require_context, read_context
from tools.withheld_documents import document_words


# Weak, so a lead's lock goes once no call holds or waits on it. In-process: the server runs one event loop.
_page_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


def _age_seconds(raised_at: str | None, now: datetime) -> int | None:
    try:
        raised = datetime.fromisoformat(str(raised_at).replace('Z', '+00:00'))
    except ValueError:
        return None
    if raised.tzinfo is None:
        raised = raised.replace(tzinfo=timezone.utc)
    return max(0, int((now - raised).total_seconds()))


def _refusal(ranker: dict | None) -> str:
    if not ranker:
        return 'Error: no thread ranks this scope; it has no conductor or workspace agent.'
    return f"Error: {ranker['label']} ranks this scope, not you."


def _read(db, thread_id: str, user_id: str, scope: str, rows: list[dict]) -> str:
    """The first QUEUE_ITEMS_CAP items in the person's order, as the Activity list sends them.

    The key of each ask a lead places ends in the version its page would show, which ``place`` checks
    against the ask as it is then.
    """
    from api.attention import QUEUE_ITEMS_CAP

    now = datetime.now(timezone.utc)
    page = rows[:QUEUE_ITEMS_CAP]
    asks = read_asks(db, user_id, [row['key'] for row in page if ask_review.lead_places(row['key'])])
    live = live_words(db, thread_id, page, asks)
    versions = {key: shown_version(ask, live.get(key)) for key, ask in asks.items()}
    readable = [{key: row[key] for key in ('key', 'kind', 'title', 'source', 'rank')}
                | {'age_seconds': _age_seconds(row.get('raised_at'), now)}
                | ({'key': f"{row['key']}@{versions[row['key']]}"} if versions.get(row['key']) else {})
                for row in page]
    return json.dumps({'scope': scope, 'count': len(rows), 'items': readable})


def _set(db, thread_id: str, user_id: str, project_id: str | None, scope: str,
         rows: list[dict], items: Any) -> str:
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        return 'Error: set requires items, a list of {key, reason}.'
    items = [item | {'key': split_version(item['key'])[0]} if isinstance(item.get('key'), str) else item
             for item in items]
    try:
        current_keys = {row['key'] for row in rows}
        validate_order(items, current_keys)
    except ValueError as exc:
        return f'Error: {exc}'
    # The queue is composed outside the lock; the write re-checks only the ranker. A key that
    # leaves the queue meanwhile is ignored on read and dropped on the next set, which also
    # forgets it was seen, so its return appears in a passive note.
    with write_transaction(db, scope='attention_rank') as tx:
        locked_scope, ranker = ranker_for(tx, user_id, project_id)
        if locked_scope != scope or not ranker or ranker['thread_id'] != thread_id:
            return _refusal(ranker)
        replace_ranks(tx, user_id, scope, thread_id, items, datetime.now(timezone.utc).isoformat(), current_keys)
    ask_place.notify(user_id, scope)
    remaining = len(rows) - len(items)
    logger.info('activity rank set scope={} count={} ranker={}', scope, len(items), thread_id)
    emit_product_event('activity_rank', 'set', thread_id=thread_id, user_id=user_id,
                       properties={'scope_kind': 'workspace' if scope == 'workspace' else 'project',
                                   'ranked': len(items), 'unranked': remaining})
    return (f'Ranked {len(items)} for {scope}; the person sees this order now.'
            + (f' {remaining} remain unranked.' if remaining else ''))


def _run(thread_id: str, actor: dict, operation: str, items: list | None, options: dict[str, Any] | None = None) -> str:
    from api.attention import activity_queue

    if operation not in ('read', 'set', 'place'):
        return 'Error: operation must be read, set or place.'
    db = get_db()
    try:
        user_id, project_id = actor['user_id'], actor['project_id']
        options = options or {}
        scope, ranker = ranker_for(db, user_id, project_id)
        if operation == 'place':
            answer = place(db, thread_id, user_id, key=options.get('key'), to=options.get('place'),
                           until=options.get('until'), reason=options.get('reason'))
            if unread(db, user_id, scope, thread_id):
                return f'{answer} {CONTINUE_REVIEW}'
            if ask_arrivals.stored(db, user_id, scope).under_way(thread_id):
                return f'{answer} {CONTINUE_ARRIVALS}'
            return answer
        if not ranker or ranker['thread_id'] != thread_id:
            return _refusal(ranker)
        # A project without a conductor reads the workspace order. The workspace
        # ranker ranks the whole workspace, never replaces it with a filtered list.
        queue_project = None if scope == 'workspace' else project_id
        if operation == 'read' and options.get('review'):
            return read_review(db, thread_id, user_id, queue_project, scope, options.get('page'))
        if operation == 'read' and options.get('arrivals'):
            return read_arrivals(db, thread_id, user_id, queue_project, scope, options.get('page'))
        if operation == 'set' and (pages := unread(db, user_id, scope, thread_id)):
            return set_refusal(pages)
        if operation == 'read':
            with account_read_snapshot(db):  # each version is of the words beside it
                rows, _, _ = activity_queue(db, user_id, project_id=queue_project, view='activity')
                return _read(db, thread_id, user_id, scope, withhold_for_activity(
                    rows, recipient=thread_id, db=db, documents=document_words(thread_id, db=db)))
        rows, _, _ = activity_queue(db, user_id, project_id=queue_project, view='activity')
        return _set(db, thread_id, user_id, project_id, scope, rows, items)
    finally:
        db.close()


class AttentionRankTool(Tool):
    @property
    def name(self) -> str:
        return 'attention_rank'

    @property
    def description(self) -> str:
        return ('Set the order the person works through Activity, and move single asks between their '
                'Today and Later. Read the items, then set items [{key, reason}] in order. Rank by the '
                'scope priorities, putting what blocks agents or a date the person set first. Unlisted '
                'items stay below ranked items; set replaces the previous order. place moves one ask, '
                'never an email draft, without touching the order: key (copy it exactly as the page shows it, version '
                'included), place (later, today or clear), an optional until date after today with '
                'later, and a reason. today brings forward an ask waiting in Later for its asker\'s '
                'date, when it holds up work your priorities rank now; it does nothing for any other '
                'ask. clear undoes your own earlier placement. The result says where the ask now is. '
                f'Write each reason, for set or place, for the person in one line, at most {REASON_MAX_CHARS} '
                'characters, built from the one priorities line or the item\'s own words it rests on, '
                'for example `Waits: newsletter and internal events`. State only what the item or '
                'priorities show; if unsure, say what it waits for. A date or a condition belongs to '
                'the line it is written on, never to a neighbouring one; copy it with the words that '
                'say what it is, or leave it out. read returns the current order. read with arrivals: '
                'true returns your priorities, then each item that reached Activity since your last '
                'arrivals read, with its own text; read with review: true returns the open review\'s '
                'pages: your priorities, then every ask you place. Both come a page at a time: with no '
                'page, each call returns the next page you haven\'t read, so call again until a page '
                'says `last page`. Call when a passive note lists new items, and when a review wake '
                'asks you to.')

    @property
    def parameters(self) -> dict[str, Any]:
        return {'type': 'object', 'additionalProperties': False, 'properties': {
            'operation': {'type': 'string', 'enum': ['read', 'set', 'place']},
            'items': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
                'properties': {'key': {'type': 'string'}, 'reason': {'type': 'string', 'maxLength': REASON_MAX_CHARS}},
                'required': ['key', 'reason']}},
            'key': {'type': 'string'},
            'place': {'type': 'string', 'enum': list(PLACES)},
            'until': {'type': 'string', 'description': 'YYYY-MM-DD'},
            'reason': {'type': 'string', 'maxLength': REASON_MAX_CHARS},
            'page': {'type': 'integer', 'minimum': 1},
            'arrivals': {'type': 'boolean'},
            'review': {'type': 'boolean'},
        }, 'required': ['operation']}

    async def execute(self, **kwargs: Any) -> str:
        context = await read_context(kwargs, _require_context)
        if isinstance(context, str):
            return context
        thread_id, actor = context
        call = (_run, thread_id, actor, kwargs.get('operation'), kwargs.get('items'), kwargs)
        if not (kwargs.get('review') or kwargs.get('arrivals')):
            return await run_in_db(*call)
        # A page starts where the one before it ended, so pages asked for together are read in turn.
        async with _page_locks.setdefault(thread_id, asyncio.Lock()):
            return await run_in_db(*call)
