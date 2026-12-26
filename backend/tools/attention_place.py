"""``attention_rank``'s ``place``: the lead moves one ask between the person's Today and Later.

The lead of the ask's own project places it, whichever list it was read from. The person's live
choice and the asker's arrived date always stand, so each is a refusal here, never a write. What
the lead read is named by the version on the key: one that has changed since is refused, and the
refusal carries its page line as it is now, since a review that has ended has no page to go back to.
The order (``activity_ranks``) is never touched.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Mapping

from loguru import logger
from infra.activity_rank_scope import ranker_for
from infra.activity_ranking import reason_problem
from infra.database import write_transaction
from plans.public import PlanInputError, ask_pages, ask_place, lead_place_line, read_asks
from prompts.ask_review import PAGE_NOW
from tools.attention_review import ask_blocks, listed, placed

PLACES = ('later', 'today', 'clear')
_VERSIONED = re.compile(r'^(.+)@([0-9a-f]{8})$')
_GONE = "{key} is no longer waiting on the person, so there's nothing to place."
_CHANGED = '{key} changed since you read it. Read its page again, then place it.'


def split_version(key: str) -> tuple[str, str | None]:
    """An Activity key as a page shows it, ``task:4f2a@7c1e0b22``, as the key and its version."""
    found = _VERSIONED.match(key)
    return (found[1], found[2]) if found else (key, None)


def place(db, thread_id: str, user_id: str, *, key: Any, to: Any, until: Any, reason: Any) -> str:
    """Check, write and answer one ``place``; every refusal says why and what to do instead."""
    today, _, _ = ask_place.person_today(db, user_id)
    if refused := _malformed(key, to, until, reason, today):
        return f'Error: {refused}'
    bare, version = split_version(key)
    try:
        ask = ask_place.probe(db, user_id, bare)
    except PlanInputError:
        return f'Error: Unknown key {bare!r}. Copy the key exactly as the page shows it.'
    source = db.execute('SELECT user_id, project_id FROM threads WHERE id=?', (ask.thread_id,)).fetchone()
    if not ask.open or source is None or source['user_id'] != user_id:
        return f'Error: {_GONE.format(key=bare)}'
    scope, ranker = ranker_for(db, user_id, source['project_id'])
    if not ranker:
        return 'Error: no thread places asks in this scope; it has no conductor or workspace agent.'
    if ranker['thread_id'] != thread_id:
        return f"Error: {ranker['label']} places asks in this scope, not you."
    if version is None:
        return (f'Error: {bare} needs its version. Copy the key exactly as the page shows it, '
                'for example task:4f2a@7c1e0b22.')
    project_id = None if scope == 'workspace' else source['project_id']
    if version != ask.version:
        return _changed(db, thread_id, user_id, project_id, bare)
    with write_transaction(db, scope='attention_place') as tx:
        # Read again inside the hold: the ask may have closed or changed since. A document's stored
        # row is found by its oldest open item, so an old one would miss the person's own choice.
        ask = ask_place.probe(tx, user_id, bare)
        if not ask.open:
            return f'Error: {_GONE.format(key=bare)}'
        same = ask.version == version
        if same:
            row = ask_place.sides(tx, user_id, bare, ask.instance)
            if refused := _stands(bare, row, to, today):
                return f'Error: {refused}'
            if to != 'clear' or row['lead_place'] is not None:
                row = ask_place.lead_move(
                    tx, row, ask, None if to == 'clear' else to, lead_id=thread_id, until=until,
                    reason=None if to == 'clear' else reason.strip(),
                    source=ask_place.Source(agent_thread_id=thread_id, project_id=source['project_id']))
    if not same:
        return _changed(db, thread_id, user_id, project_id, bare)
    ask_place.notify(user_id, scope)
    logger.info('activity place scope={} key={} place={} lead={}', scope, bare, to, thread_id)
    return lead_place_line(db, user_id, bare, row, ask, cleared=to == 'clear')


def _changed(db, thread_id: str, user_id: str, project_id: str | None, key: str) -> str:
    """The refusal for an ask that moved on, with the line its page would show now, if this lead may read it."""
    asks = read_asks(db, user_id, [key])  # before its words: an older version is only refused again
    rows = [row for row in placed(db, thread_id, user_id, listed(db, user_id, project_id)) if row['key'] == key]
    refusal = f'Error: {_CHANGED.format(key=key)}'
    if not rows or not asks[key].open:
        return refusal
    line = ask_pages.cut(ask_blocks(db, thread_id, user_id, rows, asks), [], 1).lines
    return f'{refusal} {PAGE_NOW}\n{line}'


def _malformed(key: Any, to: Any, until: Any, reason: Any, today: date) -> str | None:
    if not isinstance(key, str) or not key:
        return 'place requires key, copied exactly as the page shows it.'
    if to not in PLACES:
        return 'place must be later, today or clear.'
    if until is not None:
        if to != 'later':
            return 'An until date goes only with place later. Leave it out.'
        try:
            until = date.fromisoformat(ask_place.valid_date(until, 'until'))
        except PlanInputError as exc:
            return str(exc)
        if until <= today:
            return 'An until date must be after today. Leave it out to keep the ask in Later until your next review.'
    return None if to == 'clear' else reason_problem(split_version(key)[0], reason)


def _stands(key: str, row: Mapping[str, Any], to: str, today: date) -> str | None:
    """Why the ask stays where it is: the person's live choice, or its asker's date; else None."""
    until = row['person_until'] and date.fromisoformat(row['person_until'])
    if until == today:
        return f'{key}: the person asked to see this today, so it stays in Today until tomorrow. Leave it where it is.'
    if row['person_place'] and (until is None or until > today):
        where = 'Today' if row['person_place'] == 'today' else 'Later'
        where += f' until {until:%b} {until.day}' if until else ''
        return f'{key}: the person put this in {where} themselves, and their choice stands. Leave it where it is.'
    if to == 'clear':
        return None
    due = row['asker_due']
    if due and date.fromisoformat(due) <= today:
        return f'{key} is due {due} from its asker, so it stays in Today. Leave it where it is.'
    if to == 'today' and not due:
        return (f'{key} has no date from its asker, so place today has nothing to bring forward. '
                'To undo your own Later, use clear.')
    return None
