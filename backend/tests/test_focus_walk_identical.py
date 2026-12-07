"""The Focus walk reads each anchor once and still returns the same page.

`_OLD_RUNS_SQL` and `_old_walk` are the walk this replaced, kept here and nowhere
else, so the shorter read is proved row for row in CI instead of in a benchmark
transcript: each fixture is walked both ways and the whole `_Walk` must agree.
Every fixture also asserts the shape it exists to cover, so the comparison cannot
pass on a page that came back empty.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from infra.chat_comment_schema import CHAT_VISIBLE_CONTENT_SQL
from infra.message_update_schema import MESSAGE_UPDATE_SCHEMA_SQL
from api.thread_focus_page import (
    FOCUS_SCAN_CAP,
    _LIVE_STATUS_LIST,
    _RUN_COLUMNS,
    _VISIBLE_SQL,
    _OLDER_EXISTS_SQL,
    _Walk,
    _anchors_cte,
    _walk as walk_page,
)

_SID = "sess-walk-identical"
_CALLS = json.dumps([{"id": "c", "function": {"name": "Read", "arguments": "{}"}}])

# The two-statement walk: anchors numbered by a ROW_NUMBER window, one probe row
# beyond the cap to answer `has_more`, and a run's ends found by FIRST_VALUE and
# LAST_VALUE over each run's rows.
_OLD_RUNS_SQL = f"""
WITH {_anchors_cte(_RUN_COLUMNS)},
scanned AS (
    SELECT *, ROW_NUMBER() OVER (ORDER BY seq DESC) AS rn FROM anchors
),
bounded AS (
    SELECT id, seq, vis, weight, row_kind, turn_id, chip, rn, retry_for, error_turn,
        COALESCE(SUM(vis) OVER (ORDER BY seq DESC
            ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0) AS seg,
        CASE WHEN turn_id IS NOT NULL
            THEN turn_id IN (SELECT id FROM active_turns WHERE thread_id = :thread
                AND status IN ({_LIVE_STATUS_LIST})) END AS live
    FROM scanned WHERE rn <= :cap
),
hidden AS (
    SELECT *, MAX(CASE WHEN live IS NOT NULL THEN rn * 2 + live END) OVER (
        PARTITION BY seg ORDER BY seq DESC
        ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS prev_known
    FROM bounded WHERE vis = 0
),
split AS (
    SELECT *, SUM(CASE WHEN live IS NOT NULL AND prev_known IS NOT NULL
        AND prev_known % 2 != live THEN 1 ELSE 0 END) OVER (
        PARTITION BY seg ORDER BY seq DESC ROWS UNBOUNDED PRECEDING) AS run_no
    FROM hidden
),
ends AS (
    SELECT *,
        FIRST_VALUE(id) OVER ends_window AS newest_id,
        LAST_VALUE(id) OVER ends_window AS oldest_id
    FROM split
    WINDOW ends_window AS (PARTITION BY seg, run_no ORDER BY seq DESC
        ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)
),
turns AS (
    SELECT seg, run_no, seq, turn_id, LAG(turn_id) OVER (
        PARTITION BY seg, run_no ORDER BY seq DESC) AS newer_turn
    FROM split WHERE turn_id IS NOT NULL
),
run_turns AS (
    SELECT seg, run_no, json_group_array(turn_id ORDER BY seq ASC) AS turn_ids
    FROM turns WHERE newer_turn IS NULL OR newer_turn != turn_id
    GROUP BY seg, run_no
)
SELECT 'run' AS kind, MIN(ends.seq) AS first_seq, MAX(ends.seq) AS last_seq,
    SUM(CASE WHEN ends.retry_for IS NOT NULL AND EXISTS (
        SELECT 1 FROM bounded AS notice WHERE notice.error_turn=ends.retry_for
    ) THEN 0 ELSE 1 END) AS count, SUM(ends.weight) AS weight,
    MAX(ends.oldest_id) AS first_id, MAX(ends.newest_id) AS last_id,
    COALESCE(MAX(run_turns.turn_ids), '[]') AS turn_ids,
    json_group_array(DISTINCT ends.row_kind) AS kinds,
    substr(MAX(printf('%020d', ends.seq) || ends.chip), 21) AS browser_chip
FROM ends LEFT JOIN run_turns USING (seg, run_no)
GROUP BY ends.seg, ends.run_no
UNION ALL
SELECT 'meta', NULL, NULL, (SELECT COUNT(*) FROM anchors), 0,
    (SELECT id FROM scanned WHERE rn = MIN((SELECT COUNT(*) FROM anchors), :cap)),
    NULL, NULL, '[]', NULL
ORDER BY first_seq
"""


def _old_walk(db, thread_id: str, cursor_seq: int | None, budget: int, cap: int) -> _Walk:
    """The previous `_walk`, byte for byte, to compare the current one against."""
    args = {"thread": thread_id, "after": cursor_seq, "floor": None, "cap": cap}
    visible = db.execute(_VISIBLE_SQL, {**args, "newest_n": cap, "budget": budget}).fetchall()
    walk = _Walk(visible_ids=[row["id"] for row in reversed(visible)])
    floor = visible[-1]["seq"] if len(visible) >= budget else None
    rows = db.execute(_OLD_RUNS_SQL, {**args, "floor": floor, "newest_n": cap + 1}).fetchall()
    meta = next(row for row in rows if row["kind"] == "meta")
    walk.oldest_id = meta["first_id"]
    walk.scanned = min(meta["count"], cap)
    if floor is None:
        walk.has_more = meta["count"] > cap
    else:
        walk.has_more = db.execute(_OLDER_EXISTS_SQL, (thread_id, floor)).fetchone() is not None
    for row in rows:
        if row["kind"] != "run":
            continue
        walk.runs.append({
            "kind": "run",
            "first_id": row["first_id"],
            "last_id": row["last_id"],
            "first_seq": row["first_seq"],
            "last_seq": row["last_seq"],
            "count": row["count"],
            "turn_ids": json.loads(row["turn_ids"]),
            "weight": int(row["weight"] or 0),
            "kinds": sorted(json.loads(row["kinds"])),
            "continues_older": False,
        })
        if row["browser_chip"]:
            walk.runs[-1]["browser_chip"] = json.loads(row["browser_chip"])
    if walk.runs and walk.runs[0]["first_id"] == walk.oldest_id:
        walk.runs[0]["continues_older"] = walk.has_more
    return walk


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
    `t` tool result, `c` context event."""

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


FIXTURES = {
    "sparse": _sparse,
    "dense": _dense,
    "live_turn": _live_turn,
    "no_live_turn": _no_live_turn,
    "retry_notice": _retry_notice,
    "browser_chip": _browser_chip,
}

# `cap` below the thread's anchors exercises the cap branch; above it the budget.
_PAGE_SIZES = [(1, 4), (2, 6), (2, 8), (3, 8), (50, 8), (2, FOCUS_SCAN_CAP),
               (50, FOCUS_SCAN_CAP)]


@pytest.mark.parametrize("name", sorted(FIXTURES))
@pytest.mark.parametrize("budget,cap", _PAGE_SIZES)
def test_the_shorter_walk_returns_the_same_page(name, budget, cap):
    conn = FIXTURES[name]()
    for cursor in (None, 12, 7, 1):
        mine = walk_page(conn, _SID, cursor, budget, cap)
        theirs = _old_walk(conn, _SID, cursor, budget, cap)
        assert mine == theirs, (name, budget, cap, cursor)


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


def test_a_cursor_page_agrees_on_the_older_half():
    conn = _sparse()
    newest = walk_page(conn, _SID, None, 2, 8)
    older_than = conn.execute("SELECT seq FROM messages WHERE id = ?",
                             (newest.oldest_id,)).fetchone()[0]
    mine = walk_page(conn, _SID, older_than, 2, 8)
    assert mine == _old_walk(conn, _SID, older_than, 2, 8)
    assert mine.visible_ids and mine.has_more
    assert mine.oldest_id != newest.oldest_id, "the page moved older"


def test_an_empty_thread_walks_both_ways():
    conn = _db()
    assert walk_page(conn, _SID, None, 5, 8) == _old_walk(conn, _SID, None, 5, 8)
    assert walk_page(conn, _SID, None, 5, 8).has_more is False
