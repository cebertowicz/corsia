"""A comment side run refused because the agent's chat was too full for a copy, tried again once the chat has been
summarized.

The refusal leaves the page blocked for the agent's next break (``doceditor.side_run_not_started``), which can be
long. The turn it was refused in remembers the page here. When a summary is installed after the refused run started,
while it was being refused or later in that turn, the page is due, and the next settled tool step tries it once, off
the step's own path so the turn never waits. A try made before the provider's file has caught up with the newest step
(``fork_last_send.file_behind``) leaves the page due at the next settled step; one refused as over the window waits
for another summary; any other refusal ends it here. Each try is an exact copy or nothing, and a refused one makes
no model call.

This is memory, never the database, and only speeds up what the break does anyway: after a restart, in another turn
or when any check in ``start_again`` fails, the page is forgotten here and the agent takes it at its next break or
clean turn end.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass

from core.comment_side_run_state import _started
from core.fork_last_send import file_behind
from infra.background_tasks import track_background_task

OVER_WINDOW = "warm_fork_over_window"


@dataclass(slots=True, eq=False)
class _Page:
    node_id: str
    thread_id: str
    turn_id: str
    due: bool = False  # a summary was installed since the refused run started
    fork_id: str | None = None  # the try under way: no step starts another


_pages: dict[str, _Page] = {}
# When a thread's chat was summarized while any side run was under way: one being refused at that moment isn't in
# ``_pages`` yet. Emptied when no side run is under way.
_summarized: dict[str, float] = {}


def step_settled(thread_id: str, turn, *, summarized: bool) -> None:
    """A tool step of the thread's turn has every result in; ``summarized`` when a summary was installed there.

    Called on the event loop by all three harnesses. Costs one look at an almost always empty dict."""
    if turn is None:
        return
    if summarized and _started:
        _summarized[thread_id] = time.monotonic()
    if not _pages:
        return
    for page in [page for page in _pages.values() if page.thread_id == thread_id]:
        if page.turn_id != turn.turn_id:
            if page.fork_id is None:  # a try under way outlives its turn and is dropped at its own end
                _drop(page)
        elif summarized:
            page.due = True
        elif page.due and page.fork_id is None:
            page.fork_id = str(uuid.uuid4())
            track_background_task(asyncio.create_task(_try(page, page.fork_id)))


async def _try(page: _Page, fork_id: str) -> None:
    from infra.db_async import run_in_db

    started = False
    try:
        started = await run_in_db(_start_again, page, fork_id)
    finally:
        if not started:
            _drop(page)


def _start_again(page: _Page, fork_id: str) -> bool:
    from doceditor.side_run_not_started import start_again
    from infra.database import get_db, write_transaction

    db = get_db()
    try:
        with write_transaction(db, scope="side_run_after_summary") as connection:
            return start_again(connection, page.thread_id, page.node_id, page.turn_id, fork_id)
    finally:
        db.close()


def refused_page(fork_id: str) -> tuple[str, str, str] | None:
    """The page task, thread and running turn of a side run about to end as refused; None when no turn runs."""
    from infra.database import get_db

    db = get_db()
    try:
        row = db.execute(
            "SELECT c.node_id, c.thread_id, t.id FROM doc_page_claims c JOIN active_turns t "
            "ON t.thread_id=c.thread_id AND t.status='running' WHERE c.fork_id=?", (fork_id,)).fetchone()
        return None if row is None else (str(row[0]), str(row[1]), str(row[2]))
    finally:
        db.close()


def refused(fork_id: str, case: str, page: tuple[str, str, str] | None) -> None:
    """A side run had no exact copy to start from, and its page's end has committed. Over the window: remember
    the page for the turn's next summary, or as due if one was installed since the run started, before its copy
    was taken. The provider's file behind: a try stays due. Nothing else is kept."""
    if case == OVER_WINDOW:
        if page is not None:
            started, summarized = _started.get(fork_id), _summarized.get(page[1])
            _pages[page[0]] = _Page(*page, due=bool(started and summarized and summarized > started))
        return
    tried = _of(fork_id)
    if tried is not None and file_behind(case):
        tried.fork_id = None


def after(fork_id: str) -> str | None:
    """The refusal this run follows, for its end line; None for a run no summary started."""
    return None if _of(fork_id) is None else OVER_WINDOW


def forget(fork_id: str) -> None:
    """The run is over: its page is no longer waited for, unless ``refused`` kept it."""
    page = _of(fork_id)
    if page is not None:
        _drop(page)
    if not _started:
        _summarized.clear()


def _of(fork_id: str) -> _Page | None:
    return next((page for page in list(_pages.values()) if page.fork_id == fork_id), None)


def _drop(page: _Page) -> None:
    if _pages.get(page.node_id) is page:
        del _pages[page.node_id]
