"""``attention_rank``'s ``read`` with ``arrivals: true``: what reached Activity since the lead's last such read.

The pages are a review's (``tools.attention_review``): the priorities files, then each new ask with its
own text, cut the same way and served one call at a time. Keys the notes named that need no judging are
listed once at the end. ``plans.ask_arrivals`` keeps which notes are read.
"""
from __future__ import annotations

from typing import Any

from loguru import logger
from infra.database import write_transaction
from plans.public import ask_arrivals, ask_pages, read_asks
from prompts import ask_review as text
from tools.attention_review import TRIES, ask_blocks, listed, page_ahead, page_text, placed, priorities


def read_arrivals(db, thread_id: str, user_id: str, project_id: str | None, scope: str, page: Any) -> str:
    """One page of the new asks; the next unread one when ``page`` is None."""
    number = page
    for _ in range(TRIES):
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
        upto, keys = ask_arrivals.noted(db, thread_id, scope, after=read.arrivals_upto or 0,
                                        through=state['upto'] if state else None)
        if not keys:
            return text.NO_ARRIVALS
        if refusal := page_ahead(number, marks):
            return refusal
        rows = listed(db, user_id, project_id)
        waiting = {row['key'] for row in rows}
        mine = [row for row in placed(db, thread_id, user_id, rows) if row['key'] in set(keys)]
        asks = ask_blocks(db, thread_id, user_id, mine, read_asks(db, user_id, [row['key'] for row in mine]))
        served = ask_pages.cut([*(files if mine else []), *asks,
                                *_unjudged(keys, waiting, {row['key'] for row in mine})], marks, number)
        if number <= len(marks):
            return page_text(db, user_id, served, number, len(marks) + 1, text.PAGE_NEXT_ARRIVALS)
        with write_transaction(db, scope='activity_arrivals_page') as tx:
            recorded = ask_arrivals.turn_page(
                tx, user_id, scope, read=read, lead_id=thread_id, upto=upto,
                marks=None if served.after is None else [*marks, served.after])
        if recorded:
            logger.info('activity arrivals page scope={} page={} of={} asks={}', scope, number, served.of, len(mine))
            return page_text(db, user_id, served, number, number + 1, text.PAGE_NEXT_ARRIVALS)
    return text.ARRIVALS_FAILED.format(page=number, cause='other reads of it were under way')


def _unjudged(keys: list[str], waiting: set[str], mine: set[str]) -> list[ask_pages.Block]:
    """The noted keys with no ask to judge: gone from Activity, or another lead's to place."""
    gone = [key for key in keys if key not in waiting]
    others = [key for key in keys if key in waiting and key not in mine]
    return [ask_pages.Block((ask_pages.NOTES, order), ','.join(found), head, ', '.join(found))
            for order, head, found in (('0', text.PAGE_GONE, gone), ('1', text.PAGE_NOT_YOURS, others)) if found]
