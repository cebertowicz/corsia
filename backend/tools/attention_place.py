"""``attention_rank``'s ``place``: the lead moves one ask between the person's Today and Later.

The lead of the ask's own project places it, whichever list it was read from. The person's live
choice and the asker's arrived date always stand, so each is a refusal here, never a write. What
the lead read is named by the version on the key: one that has changed since is refused, and the
refusal carries its page line as it is now, since a review that has ended has no page to go back to.
The ask is read as its page reads it (``read_list``): one reading gives its words, its version and
whether this lead may read it at all. The write then checks all of it again on that one ask, by the
same version its page shows.
The order (``activity_ranks``) is never touched.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Mapping

from loguru import logger
from infra.activity_rank_scope import ranker_for
from infra.activity_ranking import reason_problem
from infra.conductor import WORKSPACE_SCOPE
from infra.database import write_transaction
from plans.public import (
    PlanInputError, ask_pages, ask_place, ask_review, lead_place_line, thread_paused_since, waits_for_its_agent,
)
from prompts.ask_review import NO_PRIORITIES, PAGE_NOW, PLACE_UNCHECKED
from tools.attention_live_words import version_now
from tools.attention_review import Listed, placed, read_list

PLACES = ('later', 'today', 'clear')
_VERSIONED = re.compile(r'^(.+)@([0-9a-f]{8})$')
_GONE = "{key} is no longer waiting on the person, so there's nothing to place."
_UNKNOWN = 'Unknown key {key!r}. Copy the key exactly as the page shows it.'
_DRAFT = '{key} is an email draft. Only the person or its own agent moves one. Leave it where it is.'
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
    if not ask_review.lead_places(bare):
        return f'Error: {_DRAFT.format(key=bare)}'
    try:
        ask = ask_place.probe(db, user_id, bare)
    except PlanInputError:
        return f'Error: {_UNKNOWN.format(key=bare)}'
    standing = _standing(db, thread_id, user_id, bare, ask)
    if standing.refused:
        return f'Error: {standing.refused}'
    try:
        if not ask_review.has_priorities(db, thread_id):
            return NO_PRIORITIES
    except OSError as error:
        logger.warning('activity place scope={} key={} refused cause={}', standing.scope, bare, type(error).__name__)
        return PLACE_UNCHECKED
    if version is None:
        return (f'Error: {bare} needs its version. Copy the key exactly as the page shows it, '
                'for example task:4f2a@7c1e0b22.')
    found = read_list(db, thread_id, user_id, standing.list_project, only={bare})
    if not found.asks:
        return f'Error: {_UNKNOWN.format(key=bare)}'  # as for any key no page showed it
    if version != found.asks[0].version:
        return _changed(bare, found)
    with write_transaction(db, scope='attention_place') as tx:
        # Read again inside the hold: the ask may have closed or changed since. A document's stored
        # row is found by its oldest open item, so an old one would miss the person's own choice.
        # Who leads the ask may have changed too: a new lead, another project, or a pause. So may
        # whether this lead may read it: a chat or a project made Local only.
        ask = ask_place.probe(tx, user_id, bare)
        standing = _standing(tx, thread_id, user_id, bare, ask)
        if standing.refused:
            return f'Error: {standing.refused}'
        if not placed(tx, thread_id, user_id, [found.rows[bare]]):
            return f'Error: {_UNKNOWN.format(key=bare)}'
        # The page's own version, words the ask's marker doesn't cover included: a comment read
        # since the check above is a change too.
        same = version == version_now(tx, thread_id, found.rows[bare], ask)
        if same:
            row = ask_place.sides(tx, user_id, bare, ask.instance)
            if refused := _stands(bare, row, to, today):
                return f'Error: {refused}'
            # A pull-up has nothing to bring forward while the ask waits in its own agent's Later. Stored,
            # it would act on the day that agent brings it back, on a judgment made before. It still ends
            # the lead's own Later, which would act on an older one.
            held = to == 'today' and waits_for_its_agent(tx, user_id, found.rows[bare], row, ask)
            side = None if held or to == 'clear' else to
            if side or row['lead_place'] == 'later' or (to == 'clear' and row['lead_place']):
                row = ask_place.lead_move(
                    tx, row, ask, side, lead_id=thread_id, until=until, reason=reason.strip() if side else None,
                    source=ask_place.Source(agent_thread_id=thread_id, project_id=standing.project_id))
    if not same:
        return _changed(bare, read_list(db, thread_id, user_id, standing.list_project, only={bare}))
    ask_place.notify(user_id, standing.scope)
    logger.info('activity place scope={} key={} place={} lead={}', standing.scope, bare, to, thread_id)
    return lead_place_line(db, user_id, found.rows[bare], row, ask, cleared=to == 'clear')


@dataclass(frozen=True)
class _Standing:
    """Whose an ask is to place, as things stand when it is read."""

    scope: str = ''
    project_id: str | None = None  # the ask's own
    refused: str | None = None  # why this thread can't place it

    @property
    def list_project(self) -> str | None:
        """The project whose list the ask's lead reads; None for the workspace's."""
        return None if self.scope == WORKSPACE_SCOPE else self.project_id


def _standing(db, thread_id: str, user_id: str, key: str, ask: ask_place.SourceAsk) -> _Standing:
    source = db.execute('SELECT user_id, project_id FROM threads WHERE id=?', (ask.thread_id,)).fetchone()
    if not ask.open or source is None or source['user_id'] != user_id:
        return _Standing(refused=_GONE.format(key=key))
    scope, ranker = ranker_for(db, user_id, source['project_id'])
    refused = None
    if not ranker:
        refused = 'no thread places asks in this scope; it has no conductor or workspace agent.'
    elif ranker['thread_id'] != thread_id:
        refused = f"{ranker['label']} places asks in this scope, not you."
    elif thread_paused_since(db, thread_id) is not None:
        refused = 'Plan is paused.'
    return _Standing(scope, source['project_id'], refused)


def _changed(key: str, now: Listed) -> str:
    """The refusal for an ask that moved on, with the line its page would show now, if this lead may read it."""
    refusal = f'Error: {_CHANGED.format(key=key)}'
    return f'{refusal} {PAGE_NOW}\n{ask_pages.cut(now.asks, [], 1).lines}' if now.asks else refusal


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
