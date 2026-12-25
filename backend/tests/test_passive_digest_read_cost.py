"""A digest reads the journal rows its thread missed, not the whole journal.

It runs inside the write transaction that admits each input, and production never runs
ANALYZE, so the planner's default choice is the one that counts.
"""

from __future__ import annotations

import sqlite3

import pytest

from tests.test_passive_changes import _db

_KINDS = (
    ("artifact", "unrelated", "updated"),
    ("artifact", "unrelated", "content_edited"),
    ("plan", "someone-elses-plan", "updated"),
    ("agent_roster", "user:other:workspace", "updated"),
)


@pytest.fixture
def db():
    connection = _db()
    yield connection
    connection.close()


def _journal(db: sqlite3.Connection, count: int) -> None:
    """Append ``count`` rows the thread is never owed, across the kinds a digest reads."""
    db.executemany(
        "INSERT INTO context_change_journal"
        "(object_kind,object_id,change_kind,summary,actor_thread_id,created_at) "
        "VALUES (?,?,?,'old','other','2026-12-24T00:00:00+00:00')",
        [_KINDS[index % len(_KINDS)] for index in range(count)],
    )


def _digest_steps(db: sqlite3.Connection) -> int:
    """SQLite VM steps one digest takes, for a thread that has missed exactly one change."""
    from infra.passive_changes import append_change, materialize_pending_digest

    head = db.execute("SELECT COALESCE(MAX(seq),0) FROM context_change_journal").fetchone()[0]
    db.execute("UPDATE threads SET last_context_change_seq=? WHERE id='thread'", (head,))
    append_change(
        db, object_kind="artifact", object_id="artifact", change_kind="updated", summary="missed",
    )
    db.commit()
    steps = 0

    def count() -> int:
        nonlocal steps
        steps += 1
        return 0

    db.set_progress_handler(count, 1)
    try:
        accepted = materialize_pending_digest(db, "thread")
    finally:
        db.set_progress_handler(None, 0)
    assert accepted is not None
    content = db.execute("SELECT content FROM messages WHERE id=?", (accepted.message_id,)).fetchone()[0]
    assert "missed" in content and "old" not in content
    db.commit()
    return steps


def test_a_digest_costs_the_same_however_long_the_journal_is(db, monkeypatch):
    monkeypatch.setattr("infra.passive_changes.clock_event", lambda *_args: None)
    _digest_steps(db)  # the first digest also creates rows the later ones reuse
    short = _digest_steps(db)
    _journal(db, 4000)
    assert _digest_steps(db) < short + 500


def test_the_app_note_read_never_scans_the_whole_journal(db):
    """The connected-app read runs under the write lock for every input."""
    from infra.passive_relevant import APP_NOTE_READ_SQL

    _journal(db, 4000)
    db.executemany(
        "INSERT INTO context_change_journal"
        "(object_kind,object_id,change_kind,summary,actor_thread_id,created_at) "
        "VALUES ('connected_app',?,'updated','app','other','2026-12-24T00:00:00+00:00')",
        [(f"app-{index}",) for index in range(200)],
    )
    db.commit()

    plan = [
        str(row["detail"])
        for row in db.execute(
            "EXPLAIN QUERY PLAN " + APP_NOTE_READ_SQL, (0, 1_000_000, "thread", 101)
        ).fetchall()
    ]
    assert any(
        "idx_context_changes_object" in detail or "PRIMARY KEY" in detail
        for detail in plan
    ), plan
    assert not any(detail.startswith("SCAN context_change_journal") for detail in plan), plan


def test_each_kind_a_thread_is_owed_still_reaches_it(db, monkeypatch):
    from infra.passive_changes import append_change, materialize_pending_digest
    from infra.passive_relevant import agent_roster_scope_id

    monkeypatch.setattr("infra.passive_changes.clock_event", lambda *_args: None)
    monkeypatch.setattr("infra.passive_changes._roster_content", lambda *_args: None)
    db.execute(
        "INSERT INTO plans (id,owner_kind,owner_id,created_at,updated_at) "
        "VALUES ('my-plan','thread','thread','t0','t0')"
    )
    _journal(db, 40)
    owed = (
        ("artifact", "artifact"),
        ("plan", "my-plan"),
        ("project_context", "project"),
        ("workspace_context", "workspace"),
        ("global_context", "global"),
        ("agent_roster", agent_roster_scope_id("user", "project")),
        ("thread_context", "thread"),
    )
    for kind, object_id in owed:
        append_change(
            db, object_kind=kind, object_id=object_id, change_kind="updated", summary=f"owed {kind}",
        )

    accepted = materialize_pending_digest(db, "thread")

    assert accepted is not None
    content = db.execute("SELECT content FROM messages WHERE id=?", (accepted.message_id,)).fetchone()[0]
    assert [kind for kind, _ in owed if f"owed {kind}" not in content] == []
    assert "old" not in content
