"""The Focus walk's shape: where it stops, and what it says lies beyond that stop.

Each fixture asserts the page it exists to produce, with the numbers written out, and
every cap-bound page is checked against the question `has_more` answers -- an anchor the
walk's own filters accept, older than the oldest row it read, asked of the database here
rather than taken from the walk. The comparison against the walk this replaced ran once
against `origin/dev` before it was deleted; its result is in the pull request.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from infra.chat_comment_schema import CHAT_VISIBLE_CONTENT_SQL
from infra.message_update_schema import MESSAGE_UPDATE_SCHEMA_SQL
from api.thread_focus_page import (
    FOCUS_SCAN_CAP,
    _OLDER_EXISTS_SQL,
    _VISIBLE_SQL,
    _walk as walk_page,
)

_SID = "sess-walk-identical"
_CALLS = json.dumps([{"id": "c", "function": {"name": "Read", "arguments": "{}"}}])


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    from infra.db_connection import register_message_sql_functions

    register_message_sql_functions(conn)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE messages ("
        "id TEXT PRIMARY KEY, thread_id TEXT, role TEXT, content TEXT, "
        "metadata TEXT, created_at TEXT, seq INTEGER, active_turn_id TEXT, "
        "delivery_state TEXT NOT NULL DEFAULT 'delivered', delivery_intent TEXT, "
        "input_order INTEGER)"
    )
    conn.execute(
        "CREATE TABLE active_turns (id TEXT, thread_id TEXT, status TEXT, "
        "started_at TEXT, ended_at TEXT, error TEXT)"
    )
    conn.executescript(CHAT_VISIBLE_CONTENT_SQL + MESSAGE_UPDATE_SCHEMA_SQL)
    return conn


class _Thread:
    """Appends anchors in order. `kind`: `u` human, `s` said-to-you, `w` Step,
    `t` tool result, `c` context event, `n` notice."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.n = 0

    def add(self, kind: str, turn: str | None = None, **extra) -> str:
        self.n += 1
        meta: dict = {"turn_id": turn} if turn else {}
        role, content = "assistant", ""
        if kind == "u":
            role, content = "user", f"human {self.n}"
        elif kind == "s":
            meta["for_user"] = True
            content = f"said {self.n}"
        elif kind == "w":
            meta["llm_tool_calls"] = json.loads(_CALLS)
        elif kind == "t":
            role, content = "tool", "result"
        elif kind == "c":
            role, content = "system", "ctx"
            meta["type"] = "context_event"
        elif kind == "n":
            role, content = "system", "notice"
        meta.update(extra.pop("meta", {}))
        self.conn.execute(
            "INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq,"
            "delivery_state) VALUES (?,?,?,?,?,?,?,?)",
            (
                f"m{self.n:03d}", _SID, role, extra.pop("content", content), json.dumps(meta),
                f"2026-06-12T00:{self.n // 60:02d}:{self.n % 60:02d}", self.n, "delivered",
            ),
        )
        return f"m{self.n:03d}"

    def live(self, turn_id: str, status: str = "running") -> None:
        self.conn.execute("INSERT INTO active_turns (id,thread_id,status) VALUES (?,?,?)",
                          (turn_id, _SID, status))


def _rejected_tail(t: _Thread, rows: int) -> None:
    """Rows the walk's anchor filters reject: a Step's result row, a context seed that is
    never drawn, a provider result. None of them can stop the walk's probe."""
    for i in range(rows):
        if i % 3 == 0:
            t.add("t")
        elif i % 3 == 1:
            t.add("n", meta={"type": "seed"})
        else:
            t.add("n", meta={"type": "result", "is_error": False})


def _sparse() -> sqlite3.Connection:
    """Mostly hidden: the cap decides where the walk stops, not the budget."""
    t = _Thread(_db())
    for _ in range(6):
        for kind in ("w", "w", "w", "u", "s"):
            t.add(kind, turn=f"t{(t.n // 5) % 3}")
    return t.conn


def _dense() -> sqlite3.Connection:
    """Every anchor is visible: the budget fills inside the first few rows."""
    t = _Thread(_db())
    for _ in range(12):
        t.add("u"), t.add("s")
    return t.conn


def _live_turn() -> sqlite3.Connection:
    """One Turn live and one finished, so a segment holds two runs of Steps."""
    t = _Thread(_db())
    t.add("u", "t-old")
    for _ in range(4):
        t.add("w", "t-old")
    t.add("w", "t-live")
    t.add("t", "t-live")
    t.add("w", "t-live")
    t.add("s", "t-live")
    t.add("w", "t-live")
    t.live("t-live")
    return t.conn


def _no_live_turn() -> sqlite3.Connection:
    """The same rows with nothing live: one run instead of two."""
    t = _Thread(_db())
    t.add("u", "t-old")
    for _ in range(4):
        t.add("w", "t-old")
    t.add("w", "t-live")
    t.add("t", "t-live")
    t.add("w", "t-live")
    t.add("s", "t-live")
    t.add("w", "t-live")
    return t.conn


def _retry_notice() -> sqlite3.Connection:
    """A Retry notice that sits hidden inside a run, with its error notice near it."""
    t = _Thread(_db())
    t.add("w", "t-a")
    t.add("w", "t-a")
    t.add("n", meta={"type": "llm_error", "turn_id": "t-a"})
    t.add("n", meta={"type": "activity_receipt",
                     "event_type": "system.turn.unanswered_input",
                     "failed_turn_id": "t-a"})
    t.add("w", "t-a")
    return t.conn


def _browser_chip() -> sqlite3.Connection:
    """Steps carrying a browser chip; the newest one wins within the run."""
    chip_old = {"kind": "browser", "title": "old", "url": "http://127.0.0.1:3001/a"}
    chip_new = {"kind": "browser", "title": "new", "url": "http://127.0.0.1:3001/b"}
    t = _Thread(_db())
    t.add("u", "t-a")
    t.add("w", "t-a", meta={"browser_chip": chip_old})
    t.add("w", "t-a")
    t.add("w", "t-a", meta={"browser_chip": chip_new})
    t.add("c", "t-a")
    return t.conn


def _older_history(*, under: int, turns: int, below: bool = False) -> sqlite3.Connection:
    """A thread whose oldest rows are ones the walk's filters reject.

    `under` rejected rows lie under everything, and `below` puts a single Step down there
    with them. Above sit `turns` visible inputs with Steps between, few enough that the
    walk's budget never fills: the scan cap, or the end of the thread, ends the read.
    """
    t = _Thread(_db())
    if below:
        t.add("w", "t-oldest")
    _rejected_tail(t, under)
    for turn in range(1, turns + 1):
        t.add("u", f"t{turn}")
        for _ in range(6):
            t.add("w", f"t{turn}")
    return t.conn


def _oldest_anchor(conn: sqlite3.Connection, older_than: int | None = None) -> str:
    bound = "" if older_than is None else "AND seq < ?"
    args = () if older_than is None else (older_than,)
    row = conn.execute(
        "SELECT id FROM messages WHERE thread_id = ? AND seq IS NOT NULL " + _anchor_filters()
        + bound + " ORDER BY seq LIMIT 1", (_SID, *args)).fetchone()
    return row["id"] if row else ""


def _anchor_filters() -> str:
    from api.thread_paging import _DISPLAY_ANCHOR_FILTER
    from infra.focus_rows import NEVER_DRAWN_FILTER

    return _DISPLAY_ANCHOR_FILTER + NEVER_DRAWN_FILTER


FIXTURES = {
    "sparse": _sparse,
    "dense": _dense,
    "live_turn": _live_turn,
    "no_live_turn": _no_live_turn,
    "retry_notice": _retry_notice,
    "browser_chip": _browser_chip,
    "older_history": lambda: _older_history(under=30, turns=3),
    "older_history_one_below": lambda: _older_history(under=30, turns=3, below=True),
}

# `cap` below the thread's anchors exercises the cap branch; above it the budget.
_PAGE_SIZES = [(1, 4), (2, 6), (2, 8), (3, 8), (50, 8), (2, FOCUS_SCAN_CAP),
               (50, FOCUS_SCAN_CAP)]


@pytest.mark.parametrize("name", sorted(FIXTURES))
@pytest.mark.parametrize("budget,cap", _PAGE_SIZES)
def test_the_walk_reports_what_lies_beyond_where_it_stopped(name, budget, cap):
    conn = FIXTURES[name]()
    for cursor in (None, 12, 7, 1):
        walk = walk_page(conn, _SID, cursor, budget, cap)
        assert walk.scanned <= cap, (name, budget, cap, cursor)
        assert len(walk.visible_ids) <= budget, (name, budget, cap, cursor)
        if not walk.visible_ids and walk.scanned == 0:
            assert walk.oldest_id is None and not walk.runs and not walk.has_more
            continue
        stop = conn.execute("SELECT seq FROM messages WHERE id = ?",
                            (walk.oldest_id,)).fetchone()[0]
        beyond = conn.execute(_OLDER_EXISTS_SQL, (_SID, stop)).fetchone() is not None
        if len(walk.visible_ids) < budget:  # the cap ended the read, so `stop` is its floor
            assert walk.has_more == beyond, (name, budget, cap, cursor)
            if not walk.has_more:
                assert walk.oldest_id == _oldest_anchor(conn, cursor), (name, budget, cap, cursor)


def test_the_fixtures_cover_what_they_are_named_for():
    cut = walk_page(_sparse(), _SID, None, 50, 4)  # no budget fills before the cap
    assert cut.scanned == 4 and cut.has_more, "the cap must bind"
    assert cut.runs[0]["first_id"] == cut.oldest_id and cut.runs[0]["continues_older"]
    assert cut.runs[0]["count"] == 2

    stopped = walk_page(_sparse(), _SID, None, 3, 50)  # the budget fills first
    assert stopped.scanned == 6 and stopped.has_more
    assert not any(run["continues_older"] for run in stopped.runs), stopped.runs

    dense = walk_page(_dense(), _SID, None, 2, 8)
    assert dense.visible_ids and not dense.runs, "every anchor visible: no hidden run"

    live = walk_page(_live_turn(), _SID, None, 2, 50)
    idle = walk_page(_no_live_turn(), _SID, None, 2, 50)
    assert [(run["first_id"], run["last_id"]) for run in live.runs] == [
        ("m002", "m005"), ("m006", "m008"), ("m010", "m010")]
    assert live.runs[0]["turn_ids"] == ["t-old"] and live.runs[1]["turn_ids"] == ["t-live"]
    assert [(run["first_id"], run["last_id"]) for run in idle.runs] == [
        ("m002", "m008"), ("m010", "m010")], "nothing live: the Steps stay one run"

    notice = walk_page(_retry_notice(), _SID, None, 1, 50)
    assert len(notice.runs) == 1 and notice.runs[0]["count"] == 1, notice.runs
    assert (notice.runs[0]["first_id"], notice.runs[0]["last_id"]) == ("m004", "m005")

    chip = walk_page(_browser_chip(), _SID, None, 2, 50)
    assert chip.runs[0]["browser_chip"]["title"] == "new"
    assert (chip.runs[0]["first_id"], chip.runs[0]["last_id"]) == ("m002", "m005")
    assert "context_update" in chip.runs[0]["kinds"]


def test_a_tail_of_rejected_rows_does_not_become_history():
    """30 rows under the thread's oldest anchor are not older pages: with the read short of
    the scan cap the walk says there is nothing older, and its boundary is that anchor."""
    conn = _older_history(under=30, turns=3)
    walk = walk_page(conn, _SID, None, 10, FOCUS_SCAN_CAP)
    assert len(walk.visible_ids) == 3 and walk.scanned == 21, walk.scanned
    assert walk.has_more is False, "a rejected tail is not an older page"
    assert walk.oldest_id == _oldest_anchor(conn) == "m031", walk.oldest_id


def test_a_tail_below_the_scan_cap_is_still_checked_for_an_older_anchor():
    """Where the read fills the cap, the answer needs a look: the tail is walked, and what
    lies under it decides the page."""
    no_anchor = _older_history(under=30, turns=1)  # 7 anchors, cap 7: nothing under the tail
    walk = walk_page(no_anchor, _SID, None, 10, 7)
    assert walk.scanned == 7 and walk.has_more is False, (walk.scanned, walk.has_more)
    assert walk.oldest_id == "m031", walk.oldest_id  # the cap cut here, above the tail

    one_anchor = _older_history(under=30, turns=1, below=True)  # one Step under the tail
    walk = walk_page(one_anchor, _SID, None, 10, 7)
    assert walk.scanned == 7 and walk.has_more is True, (walk.scanned, walk.has_more)
    assert walk.oldest_id == "m032", walk.oldest_id  # ... and the walk stopped above it
    assert not any(run["continues_older"] for run in walk.runs), walk.runs


def test_an_older_page_starts_where_the_newest_one_stopped():
    conn = _sparse()
    newest = walk_page(conn, _SID, None, 2, 8)
    older_than = conn.execute("SELECT seq FROM messages WHERE id = ?",
                             (newest.oldest_id,)).fetchone()[0]
    older = walk_page(conn, _SID, older_than, 2, 8)
    assert older.visible_ids and older.has_more
    assert older.oldest_id != newest.oldest_id, "the page moved older"
    id_to_seq = {row["id"]: row["seq"] for row in
                 conn.execute("SELECT id, seq FROM messages").fetchall()}
    assert max(id_to_seq[i] for i in older.visible_ids) < min(
        id_to_seq[i] for i in newest.visible_ids), "the older page is entirely older"


def test_an_empty_thread_walks():
    walk = walk_page(_db(), _SID, None, 5, 8)
    assert walk.visible_ids == [] and walk.runs == []
    assert walk.oldest_id is None and walk.scanned == 0
    assert walk.has_more is False, "nothing was read and nothing lies older"


def test_the_budget_is_what_stops_a_walk_with_history_below():
    """The page that fills its budget stops mid-thread, so an older page follows even
    though the rejected tail under the thread holds no anchor of its own."""
    conn = _older_history(under=30, turns=3)
    walk = walk_page(conn, _SID, None, 2, FOCUS_SCAN_CAP)
    assert len(walk.visible_ids) == 2, "the budget fills, so the walk stops at `floor`"
    assert walk.has_more is True and walk.scanned < FOCUS_SCAN_CAP
    assert walk.oldest_id == "m038", walk.oldest_id  # the middle input, where the budget ran out
