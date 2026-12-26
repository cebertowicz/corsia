"""``attention_rank``'s ``read`` with ``review: true``: the open review, a page at a time.

First the priorities files that rank the lead's own work, then every ask it places, oldest first and
each with its own text. The review starts at the first page and ends when the last one is served
(``plans.ask_review`` stores both). With no page named, a call serves the next page not yet read, so
a lead that lost its place just calls again; calls made together each get their own page.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from loguru import logger
from core.token_estimation import _estimate_tokens
from infra import config
from infra.activity_queue_base import flat
from infra.database import write_transaction
from plans.public import (
    Withheld, annotate_places, ask_pages, ask_place, ask_review, asker_dates, open_asks_sql, read_asks,
)
from prompts import ask_review as text
from registry.priorities_ownership import agent_priorities_files
from tools.withheld_documents import document_words

#: Calls made together race for the next page; each loser reads the list again and takes the one after.
TRIES = 8


def read_review(db, thread_id: str, user_id: str, project_id: str | None, scope: str, page: Any) -> str:
    """One page of this lead's open review; the next unread one when ``page`` is None."""
    number = page
    for _ in range(TRIES):
        review = ask_review.stored(db, user_id, scope)
        if review.review_lead != thread_id:
            return text.NO_REVIEW
        marks = _marks(review)
        number = len(marks) + 1 if page is None else page
        if refusal := page_ahead(number, marks):
            return refusal
        try:
            files = priorities(db, thread_id)
        except (OSError, UnicodeError) as error:
            logger.warning('activity review page {} unread scope={} cause={}', number, scope, type(error).__name__)
            return text.PAGE_FAILED.format(page=number, cause='a priorities file could not be opened')
        rows = placed(db, thread_id, user_id, listed(db, user_id, project_id))
        asks = read_asks(db, user_id, [row['key'] for row in rows])
        served = None
        if files:
            served = ask_pages.cut([*files, *ask_blocks(db, thread_id, user_id, rows, asks)], marks, number)
            if number <= len(marks):
                return page_text(db, user_id, served, number, len(marks) + 1, text.PAGE_NEXT_REVIEW)
        state = None
        if served is not None and served.after is not None:
            state = json.dumps({'marks': [*marks, served.after], 'of': served.of})
        covers = sorted(f'{key}@{ask.version}' for key, ask in asks.items())
        if not _record(db, user_id, scope, review, thread_id, covers, state):
            continue
        if served is None:
            return text.NO_PRIORITIES
        shown = page_text(db, user_id, served, number, number + 1, text.PAGE_NEXT_REVIEW)
        logger.info('activity review page scope={} page={} of={} asks={} tokens={}',
                    scope, number, served.of, len(rows), _estimate_tokens(shown))
        return shown
    return text.PAGE_FAILED.format(page=number, cause='other reads of it were under way')


def page_ahead(number: Any, marks: list[list[Any]]) -> str | None:
    """Why page ``number`` can't be read yet, or None: a page starts where the one before it ended."""
    if isinstance(number, int) and not isinstance(number, bool) and 1 <= number <= len(marks) + 1:
        return None
    return text.PAGE_AHEAD.format(page=number, next=len(marks) + 1)


def unread(db, user_id: str, scope: str, thread_id: str) -> tuple[int, int] | None:
    """The first and last page this lead hasn't read of a review it has started, or None."""
    review = ask_review.stored(db, user_id, scope)
    if review.review_lead != thread_id or not review.review_pages:
        return None
    state = json.loads(review.review_pages)
    following = len(state['marks']) + 1
    return following, max(state['of'], following)


def set_refusal(pages: tuple[int, int]) -> str:
    """Why ``set`` waits until the review's pages are read."""
    first, last = pages
    if first == last:
        return text.SET_UNREAD.format(pages=f'page {first}', them='it')
    return text.SET_UNREAD.format(pages=f'pages {first}-{last}', them='them')


def priorities(db, thread_id: str) -> list[ask_pages.Block]:
    """The priorities files that rank this lead's work, as they are; one with nothing in it is left out."""
    blocks = []
    for index, path in enumerate(agent_priorities_files(thread_id, workspace=Path(config.WORKSPACE), db=db)):
        if path.is_file() and (body := path.read_text(encoding='utf-8')).strip():
            version = hashlib.sha256(body.encode()).hexdigest()[:8]
            blocks.append(ask_pages.Block((ask_pages.FILES, str(index)), version,
                                          text.PAGE_FILE.format(name=ask_review.named(path)), body))
    return blocks


def ask_blocks(db, thread_id: str, user_id: str, rows: list[dict[str, Any]], asks: dict) -> list[ask_pages.Block]:
    """Each ask as its page shows it, oldest first: when it was raised never changes with a move."""
    now = datetime.now(timezone.utc)
    dates = asker_dates(db, user_id, asks)
    reasons = _review_reasons(db, thread_id, rows)
    reader = db.execute('SELECT title FROM threads WHERE id=?', (thread_id,)).fetchone()['title']
    blocks = []
    for row in rows:
        key, version = row['key'], asks[row['key']].version
        raised = _instant(row['raised_at'])
        head = text.PAGE_ASK.format(
            key=f'{key}@{version}', kind=row['kind'], title=flat(row['title']), age=_age(raised, now),
            place=_place(row['place'], row['place_reason'], reader),
        ) + _days(row['place_reason'], dates.get(key))
        order = (ask_pages.ASKS, raised.isoformat(timespec='microseconds') if raised else '', key)
        blocks.append(ask_pages.Block(order, str(version), head, _text(row, reasons)))
    return sorted(blocks, key=lambda block: block.order)


def listed(db, user_id: str, project_id: str | None) -> list[dict[str, Any]]:
    """Every ask on the list, one its agent set aside included, each with its place."""
    from api.attention import activity_lists

    rows = activity_lists(db, user_id, project_id=project_id, view='activity')[0]
    annotate_places(db, user_id, rows)
    return rows


def placed(db, thread_id: str, user_id: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Those this lead places and may read."""
    return ask_review.placed_by(db, user_id, thread_id, rows, documents=document_words(thread_id, db=db))


def _record(db, user_id: str, scope: str, review: ask_review.Review, thread_id: str,
            covers: list[str], pages: str | None) -> bool:
    """Store that this page was served; False when the review moved since it was read."""
    now = datetime.now(timezone.utc).isoformat()
    with write_transaction(db, scope='activity_review_page') as tx:
        if ask_review.stored(tx, user_id, scope) != review:
            return False
        if review.review_pages is None:
            ask_review.start(tx, user_id, scope, lead_id=thread_id, covers=covers, pages=pages or '', now=now)
        return ask_review.turn_page(tx, user_id, scope, lead_id=thread_id, pages=pages, now=now)


def _marks(review: ask_review.Review) -> list[list[Any]]:
    return json.loads(review.review_pages)['marks'] if review.review_pages else []


def page_text(db, user_id: str, page: ask_pages.Page, number: int, following: int, more: str) -> str:
    """The page as the lead reads it; an earlier page read again still names the next unread one."""
    today = [text.PAGE_TODAY.format(today=ask_place.person_today(db, user_id)[0].isoformat())] if number == 1 else []
    title = (text.PAGE_ASKS if page.asks else text.PAGE_PRIORITIES).format(page=number, of=page.of)
    ends = text.PAGE_LAST if page.after is None else more.format(page=following)
    return '\n'.join([*today, title, page.lines, ends])


def _place(place: str, reason: dict[str, Any] | None, reader: str) -> str:
    """The ask's place with its cause in one phrase, so a lead knows whose choice it is."""
    if reason is None:
        return text.PLACE_DEFAULT
    by, why, day, note = reason['by'], reason['reason'], reason.get('date'), reason.get('note')
    if by == 'person':
        return {'today': text.PLACE_PERSON_TODAY, 'back_today': text.PLACE_PERSON_BACK,
                'until': text.PLACE_PERSON_UNTIL.format(date=day)}.get(why, text.PLACE_PERSON_LATER)
    if by == 'agent':
        return text.PLACE_AGENT
    if by == 'asker':
        return (text.PLACE_ASKER_LATER if place == 'later' else text.PLACE_ASKER_DUE).format(date=day)
    if place == 'later':
        return text.PLACE_LEAD_LATER.format(note=note)
    if reason.get('name') == reader:
        return text.PLACE_LEAD_TODAY.format(note=note)
    return text.PLACE_OTHER_LEAD_TODAY.format(name=reason.get('name'), note=note)


def _days(reason: dict[str, Any] | None, due: str | None) -> str:
    until = reason.get('date') if reason and reason['by'] in ('person', 'lead') else None
    return (f', until {until}' if until else '') + (f', due {due}' if due else '')


def _text(row: dict[str, Any], reasons: dict[str, str]) -> str:
    """The ask's own words on one line, so nothing in them can read as a line of the page."""
    kind, detail = row['kind'], row['detail']
    if kind == 'decision':
        return flat(_decision_text(detail))
    if kind == 'review':
        return flat(reasons.get(detail['artifact_id']))
    if kind == 'draft':
        return flat(_draft_body(row))
    return flat(detail.get('text') if kind == 'message' else detail.get('description'))


def _decision_text(detail: dict[str, Any]) -> str:
    said = [f'{label}: {detail[name]}' for label, name in (
        ('Context', 'context'), ('Trade-off', 'tradeoff'),
        ('Recommendation', 'recommendation'), ('Why', 'rationale')) if detail.get(name)]
    options = '; '.join(' - '.join(filter(None, (option.get('label'), option.get('description'))))
                        for option in detail.get('options') or [])
    return ' '.join([*said, *([f'Options: {options}'] if options else [])])


def _review_reasons(db, thread_id: str, rows: list[dict[str, Any]]) -> dict[str, str]:
    """What each document's open review requests ask, newest first, whole: a row's title is cut.

    A row is judged by the chat that asked last, so an older request this lead may not read is
    judged here, and says why its words are missing.
    """
    withheld = Withheld(thread_id, db=db)
    documents = [row['detail']['artifact_id'] for row in rows if row['kind'] == 'review']
    said: dict[str, list[str]] = {}
    if documents:
        for hold in db.execute(
            open_asks_sql('l.artifact_id, h.reason, p.owner_kind, p.owner_id', by='all')
            + ' AND l.artifact_id IN (SELECT value FROM json_each(?)) ORDER BY h.created_at DESC, h.id DESC',
            (json.dumps(documents),),
        ):
            asked = said.setdefault(str(hold['artifact_id']), [])
            reason = withheld.owner(hold['owner_kind'], hold['owner_id']) or hold['reason']
            if reason and reason not in asked:
                asked.append(reason)
    return {document: ' / '.join(asked) for document, asked in said.items()}


def _draft_body(row: dict[str, Any]) -> str | None:
    from connections.mail.email_document import parse_document
    from tools.action_gate import _read_bytes

    raw = _read_bytes(row['open']['path']) if row['open'] else None
    try:
        parsed = parse_document(raw.decode('utf-8')) if raw is not None else None
    except (UnicodeError, ValueError):
        parsed = None
    return parsed['body'] if parsed else None


def _instant(value: str | None) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _age(raised: datetime | None, now: datetime) -> str:
    if raised is None:
        return 'unknown'
    hours = max(0, int((now - raised).total_seconds())) // 3600
    if hours >= 24:
        return f'{hours // 24}d'
    return f'{hours}h' if hours else 'under 1h'
