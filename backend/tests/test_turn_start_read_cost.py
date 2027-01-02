"""The two history look-ups a turn start makes under the write lock read recent rows, not the whole chat (#4697)."""
from __future__ import annotations

import json
import random
import sqlite3
from contextlib import closing

import pytest

from infra import error_recovery, passive_digest
from infra.database import initialize_schema

EVENT = {"type": "context_event", "event_type": "e"}


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.row_factory = sqlite3.Row
        initialize_schema(connection)
        connection.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES ('t','u','T','x','x')")
        yield connection


def _at(second: int) -> str:
    return f"2026-10-09T{second // 3600:02d}:{second // 60 % 60:02d}:{second % 60:02d}"


def _add(
    db, seq: int, role: str, meta: dict, *, second: int | None = None, is_input: bool = False, turn: str | None = None,
) -> str:
    db.execute(
        "INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq,input_order,delivery_state,"
        "active_turn_id) VALUES (?,'t',?,'x',?,?,?,?,'delivered',?)",
        (f"m{seq}", role, json.dumps(meta), _at(seq if second is None else second), seq,
         seq if is_input or turn else None, turn),
    )
    return f"m{seq}"


def _turn(db, name: str, second: int) -> None:
    db.execute(
        "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch) "
        "VALUES (?,'t',0,'m','completed',?,'b')", (name, _at(second) + ".250000+00:00"))


def _steps(db, run) -> int:
    """SQLite work done by ``run``, in units of 20 virtual-machine steps."""
    ticks = []
    db.set_progress_handler(lambda: ticks.append(1), 20)
    try:
        run()
    finally:
        db.set_progress_handler(None, 0)
    return len(ticks)


def _stamp_steps(db, history: int, *, error: bool) -> int:
    """A chat with ``history`` rows, none addressed to the person, then two turns of five rows."""
    for seq in range(1, history + 1):
        _add(db, seq, "assistant", {"llm_tool_calls": []})
    for name, first in (("older", history + 1), ("before", history + 6)):
        _turn(db, name, first)
        for seq in range(first, first + 5):
            _add(db, seq, "system", {"type": "llm_error"} if error and seq == history + 8 else EVENT,
                 turn=name if seq == first else None)
    _turn(db, "now", history + 20)
    stamped: list[str] = []
    steps = _steps(db, lambda: stamped.extend(error_recovery.stamp_at_turn_start(db, "t", "now", [])))
    assert stamped == ([f"m{history + 8}"] if error else [])
    db.execute("DELETE FROM messages")
    db.execute("DELETE FROM active_turns")
    return steps


@pytest.mark.parametrize("error", [False, True])
def test_stamping_errors_costs_the_last_turns_not_the_chat(db, error):
    assert _stamp_steps(db, 3000, error=error) <= _stamp_steps(db, 30, error=error) + 5


def _clock_steps(db, monkeypatch, history: int) -> int:
    """``history`` inputs, a clock stamp among the newest, and a checkpoint that folded them all."""
    for seq in range(1, history + 1):
        stamp = {"context_clock_at": "2026-10-09T10:00:00+00:00"} if seq == history - 5 else {}
        _add(db, seq, "system", {**EVENT, **stamp}, is_input=True)
    monkeypatch.setattr(passive_digest, "current_installed_through_seq", lambda *_a, **_k: history)
    events: list[dict | None] = []
    steps = _steps(db, lambda: events.append(passive_digest.clock_event(db, "t", "2026-10-09T10:01:00+00:00")))
    assert events[0] is not None, "a folded stamp must not hold the clock line back"
    db.execute("DELETE FROM messages")
    return steps


def test_the_clock_look_up_after_a_checkpoint_costs_recent_inputs_not_every_input(db, monkeypatch):
    assert _clock_steps(db, monkeypatch, 3000) <= _clock_steps(db, monkeypatch, 30) + 5


def _expected(db) -> set[str]:
    """The rule itself, over the whole chat: open errors after the newest row the person must read."""
    newest = db.execute(
        f"SELECT COALESCE(MAX(seq),0) FROM messages WHERE thread_id='t' AND ({error_recovery._BLOCKING})").fetchone()[0]
    return {row[0] for row in db.execute(
        f"SELECT id FROM messages WHERE thread_id='t' AND seq>? AND {error_recovery._OPEN_ERROR}", (newest,))}


@pytest.mark.parametrize("seed", range(25))
def test_every_turn_start_stamps_exactly_what_a_whole_chat_read_would(db, seed):
    pick = random.Random(seed)
    kinds = (
        ("assistant", {"llm_tool_calls": []}), ("system", EVENT), ("system", {"type": "llm_error"}),
        ("system", {"type": "cc_error"}), ("assistant", {"for_user": True}), ("system", {"type": "sandbox_denial"}),
        ("user", {"sender_kind": "agent"}),
    )
    seq = second = stamped = 0
    for turn in range(40):
        second += pick.randint(0, 1)
        name = f"turn{turn}"
        _turn(db, name, second)
        by_person = pick.random() < 0.2
        claim = {"role": "user", "content": "x", "metadata": "{}"} if by_person else {
            "role": "system", "content": "x", "metadata": json.dumps(EVENT)}
        expected = set() if by_person else _expected(db)
        assert set(error_recovery.stamp_at_turn_start(db, "t", name, [claim])) == expected
        stamped += len(expected)
        rows = [pick.choices(kinds, weights=(6, 4, 2, 1, 1, 1, 2))[0] for _ in range(pick.randint(0, 5))]
        # The claimed input takes its place while the turn runs, maybe after other rows; an
        # event's turn can also end with nothing placed.
        placed = pick.randint(0, len(rows)) if by_person or pick.random() < 0.9 else None
        if placed is not None:
            rows.insert(placed, (claim["role"], json.loads(claim["metadata"])))
        for index, (role, meta) in enumerate(rows):
            seq, second = seq + 1, second + pick.randint(0, 1)
            # Any row can be dated before its place: its writer may have waited for the lock.
            dated = max(0, second - 5) if pick.random() < 0.3 else second
            _add(db, seq, role, meta, second=dated, turn=name if index == placed else None)
    assert stamped, "the history never exercised a stamp"
