"""``attention_rank``'s ``read`` with ``arrivals: true``: what reached Activity since the lead's last such read.

The pages are a review's (``tools.attention_review``): the priorities files, then each new ask with its
own text, cut the same way and served one call at a time. Keys the notes named that need no judging are
listed once after them. ``plans.ask_arrivals`` keeps which notes are read.
"""
from __future__ import annotations

from typing import Any

from loguru import logger
from infra.database import write_transaction
from plans.public import ask_arrivals, ask_pages, ask_review
from prompts import ask_review as text
from tools.attention_review import page_ahead, page_text, priorities, read_list


def read_arrivals(db, thread_id: str, user_id: str, project_id: str | None, scope: str, page: Any) -> str:
    """One page of the new asks; the next unread one when ``page`` is None."""
    read = ask_arrivals.stored(db, user_id, scope)
    state = read.under_way(thread_id)
    marks = state['marks'] if state else []
    number = len(marks) + 1 if page is None else page
    try:
        files = priorities(db, thread_id)
    except (OSError, UnicodeError) as error:
        logger.warning('activity arrivals page {} unread scope={} cause={}', number, scope, type(error).__name__)
        return text.ARRIVALS_FAILED.format(page=number, cause='a priorities file could not be opened')
    if not files:
        return text.NO_PRIORITIES
    upto, named = ask_arrivals.noted(db, thread_id, scope, after=read.arrivals_upto or 0,
                                     through=state['upto'] if state else None)
    keys = [key for key in named if ask_review.lead_places(key)]
    if not keys:
        if named:  # notes with nothing for a lead to place count as read
            with write_transaction(db, scope='activity_arrivals_page') as tx:
                ask_arrivals.turn_page(tx, user_id, scope, read=read, lead_id=thread_id, upto=upto, marks=None)
        return text.NO_ARRIVALS
    if refusal := page_ahead(number, marks):
        return refusal
    found = read_list(db, thread_id, user_id, project_id, only=set(keys))
    mine = {block.order[-1] for block in found.asks}
    unjudged = _unjudged(keys, found.waiting, mine)
    served = ask_pages.cut([*(files if mine else []), *found.asks, *unjudged], marks, number)
    if number <= len(marks):
        return page_text(db, user_id, served, number, len(marks) + 1, text.PAGE_NEXT_ARRIVALS)
    with write_transaction(db, scope='activity_arrivals_page') as tx:
        recorded = ask_arrivals.turn_page(
            tx, user_id, scope, read=read, lead_id=thread_id, upto=upto,
            marks=None if served.after is None else [*marks, served.after])
    if not recorded:  # only a new lead's own read moves this one's
        return text.ARRIVALS_FAILED.format(page=number, cause='other reads of it were under way')
    logger.info('activity arrivals page scope={} page={} of={} asks={}', scope, number, served.of, len(mine))
    return page_text(db, user_id, served, number, number + 1, text.PAGE_NEXT_ARRIVALS)


def _unjudged(keys: list[str], waiting: frozenset[str], mine: set[str]) -> list[ask_pages.Block]:
    """The noted keys with no ask to judge: gone from Activity, or another lead's to place."""
    gone = [key for key in keys if key not in waiting]
    others = [key for key in keys if key in waiting and key not in mine]
    return [ask_pages.Block((ask_pages.NOTES, order), ','.join(found), head, ', '.join(found))
            for order, head, found in (('0', text.PAGE_GONE, gone), ('1', text.PAGE_NOT_YOURS, others)) if found]
