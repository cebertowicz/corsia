"""A digest reads the journal rows its thread missed, not the whole journal.

It runs inside the write transaction that admits each input, and production never runs
ANALYZE, so the planner's default choice is the one that counts.
"""

from __future__ import annotations

import sqlite3

import pytest

from infra.passive_digest import DETAIL_LIMIT
from infra.passive_relevant import _ROWS_WALKED, OWED_ROWS
from tests.test_passive_changes import _db

_KINDS = (
    ("artifact", "unrelated", "updated"),
    ("artifact", "unrelated", "content_edited"),
    ("plan", "someone-elses-plan", "updated"),
    ("agent_roster", "user:other:workspace", "updated"),
    ("connected_app", "someone-elses-app", "updated"),
)


@pytest.fixture
def db():
    connection = _db()
    yield connection
    connection.close()


def _journal(db: sqlite3.Connection, count: int, kinds=_KINDS) -> None:
    """Append ``count`` rows the thread is never owed, across the kinds a digest reads."""
    db.executemany(
        "INSERT INTO context_change_journal"
        "(object_kind,object_id,change_kind,summary,actor_thread_id,created_at) "
        "VALUES (?,?,?,'old','other','2026-12-24T00:00:00+00:00')",
        [kinds[index % len(kinds)] for index in range(count)],
    )


def _register(db: sqlite3.Connection, count: int) -> None:
    """Register ``count`` documents to the thread: document-0, document-1 and so on."""
    for index in range(count):
        db.execute(
            "INSERT INTO artifact_identities(id,integration,type,external_id,created_at,updated_at) "
            "VALUES (?,'github','pr',?,'t0','t0')", (f"document-{index}", f"document-{index}"),
        )
        db.execute(
            "INSERT INTO artifact_registrations(id,artifact_id,parent_thread_id,created_at,updated_at) "
            "VALUES (?,?,'thread','t0','t0')", (f"registration-{index}", f"document-{index}"),
        )


def _digest_steps(db: sqlite3.Connection, unowed: int = 0) -> int:
    """SQLite VM steps one digest takes, for a thread that missed one change it is owed and ``unowed`` others."""
    from infra.passive_changes import append_change, materialize_pending_digest

    head = db.execute("SELECT COALESCE(MAX(seq),0) FROM context_change_journal").fetchone()[0]
    db.execute("UPDATE threads SET last_context_change_seq=? WHERE id='thread'", (head,))
    _journal(db, unowed, _KINDS[:4])  # app rows have their own read, tested below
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


def test_a_digest_costs_the_same_however_much_a_quiet_thread_missed(db, monkeypatch):
    monkeypatch.setattr("infra.passive_changes.clock_event", lambda *_args: None)
    _digest_steps(db)  # the first digest also creates rows the later ones reuse
    few = _digest_steps(db, unowed=_ROWS_WALKED + 100)
    assert _digest_steps(db, unowed=4 * _ROWS_WALKED) < few + 500


def test_a_quiet_thread_does_not_revisit_the_shared_context_changes_it_has_read(db, monkeypatch):
    monkeypatch.setattr("infra.passive_changes.clock_event", lambda *_args: None)
    _digest_steps(db)
    shared = (("workspace_context", "workspace", "updated"), ("global_context", "global", "updated"))
    _journal(db, 20, shared)
    few = _digest_steps(db, unowed=_ROWS_WALKED + 100)
    _journal(db, 3000, shared)
    assert _digest_steps(db, unowed=_ROWS_WALKED + 100) < few + 500


def test_a_caught_up_thread_does_not_look_up_every_document_it_registered(db, monkeypatch):
    monkeypatch.setattr("infra.passive_changes.clock_event", lambda *_args: None)
    _digest_steps(db)
    few = _digest_steps(db)
    _register(db, 1000)
    assert _digest_steps(db) < few + 500


def test_a_thread_owed_many_of_the_newest_rows_does_not_look_up_its_documents(db):
    """1,000 documents, 12,000 missed rows, one in ten owed: the newest 2,000 rows fill the digest."""
    from infra.passive_relevant import relevant_changes

    _register(db, 1000)
    after = db.execute("SELECT COALESCE(MAX(seq),0) FROM context_change_journal").fetchone()[0]
    _journal(db, 12_000, tuple(
        ("artifact", f"document-{index // 10}" if index % 10 == 0 else "unrelated", "updated")
        for index in range(10_000)
    ))
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    found, overflow = relevant_changes(
        db, thread_id="thread", user_id="user", project_id="project", after=after, through=after + 12_000,
    )
    db.set_trace_callback(None)

    assert len(found) == DETAIL_LIMIT and overflow
    assert [sql for sql in statements if "AS object CROSS JOIN" in sql] == []


@pytest.mark.parametrize("walked", (_ROWS_WALKED, 40, 1))
def test_the_newest_owed_rows_are_the_same_however_far_the_walk_goes(db, monkeypatch, walked):
    """More owed rows than a digest holds, spread over stretches that are walked and looked up.

    With 50 documents and one row walked first, the next two stretches (10 and 100 rows) are
    walked too, and the rest is looked up.
    """
    from infra.passive_relevant import relevant_changes

    monkeypatch.setattr("infra.passive_relevant._ROWS_WALKED", walked)
    _register(db, 50)
    after = db.execute("SELECT COALESCE(MAX(seq),0) FROM context_change_journal").fetchone()[0]
    _journal(db, 1000, (*_KINDS[:4], ("artifact", "artifact", "updated"), _KINDS[0], ("global_context", "global", "updated")))

    found, overflow = relevant_changes(
        db, thread_id="thread", user_id="user", project_id="project", after=after, through=after + 1000,
    )

    owed = [after + index for index in range(1, 1001) if index % 7 in (5, 0)]
    assert [row["seq"] for row in found] == owed[::-1][:DETAIL_LIMIT]
    assert overflow


@pytest.mark.parametrize("walked", (_ROWS_WALKED, 5, 1))
def test_walking_and_looking_up_return_the_same_rows(db, monkeypatch, walked):
    from infra.passive_relevant import agent_roster_scope_id, corsia_agent_contact_scope_id, relevant_changes

    monkeypatch.setattr("infra.passive_relevant._ROWS_WALKED", walked)
    db.execute(
        "INSERT INTO plans (id,owner_kind,owner_id,created_at,updated_at) "
        "VALUES ('my-plan','thread','thread','t0','t0')"
    )
    # (kind, id, change, actor, created, owed)
    rows = (
        ("artifact", "artifact", "updated", "other", "2026-12-24", True),
        ("artifact", "artifact", "updated", "thread", "2026-12-24", False),  # its own change
        ("artifact", "artifact", "content_edited", "other", "2026-12-24", False),  # registered, not reviewing
        ("artifact", "reviewed", "content_edited", "other", "2026-12-24", True),
        ("artifact", "reviewed", "content_edited", "other", "2026-12-20", False),  # before the request
        ("artifact", "reviewed", "updated", "other", "2026-12-24", False),  # reviewing, not registered
        ("artifact", "unrelated", "updated", "other", "2026-12-24", False),
        ("plan", "my-plan", "updated", None, "2026-12-24", True),
        ("plan", "someone-elses-plan", "updated", None, "2026-12-24", False),
        ("project_context", "project", "updated", None, "2026-12-24", True),
        ("project_context", "another-project", "updated", None, "2026-12-24", False),
        ("workspace_context", "workspace", "updated", None, "2026-12-24", True),
        ("global_context", "global", "updated", None, "2026-12-24", True),
        ("agent_roster", agent_roster_scope_id("user", "project"), "updated", None, "2026-12-24", True),
        ("agent_roster", corsia_agent_contact_scope_id("user"), "updated", None, "2026-12-24", True),
        ("agent_roster", "user:other:workspace", "updated", None, "2026-12-24", False),
    )
    assert {row[0] for row in rows if row[-1]} == set(OWED_ROWS), "a kind of row has no case here"
    after = db.execute("SELECT COALESCE(MAX(seq),0) FROM context_change_journal").fetchone()[0]
    db.executemany(
        "INSERT INTO context_change_journal"
        "(object_kind,object_id,change_kind,summary,actor_thread_id,created_at) VALUES (?,?,?,?,?,?)",
        [(kind, object_id, change, str(owed), actor, f"{day}T00:00:00+00:00")
         for kind, object_id, change, actor, day, owed in rows],
    )

    found, overflow = relevant_changes(
        db, thread_id="thread", user_id="user", project_id="project", after=after, through=after + len(rows),
        watched={"reviewed": "2026-12-23T00:00:00+00:00"},
    )

    expected = [after + index for index, row in enumerate(rows, 1) if row[-1]]
    assert [row["seq"] for row in found] == expected[::-1]
    assert [row["object_id"] for row in found if row["review_row"]] == ["reviewed"]
    assert overflow is False


def test_the_app_note_read_visits_only_the_app_rows_a_thread_missed(db):
    from infra.passive_relevant import APP_NOTE_READ_SQL

    def read(after: int) -> tuple[int, int]:
        steps = 0

        def count() -> int:
            nonlocal steps
            steps += 1
            return 0

        db.set_progress_handler(count, 1)
        try:
            rows = db.execute(APP_NOTE_READ_SQL, (after, 1_000_000, "thread")).fetchall()
        finally:
            db.set_progress_handler(None, 0)
        return steps, len(rows)

    def app_rows(count: int) -> int:
        """Append ``count`` rows for each of three apps and return the journal's head."""
        db.executemany(
            "INSERT INTO context_change_journal(object_kind,object_id,change_kind,summary,created_at) "
            "VALUES ('connected_app',?,'updated','app','2026-12-24T00:00:00+00:00')",
            [(f"app-{index % 3}",) for index in range(3 * count)],
        )
        return db.execute("SELECT MAX(seq) FROM context_change_journal").fetchone()[0]

    head = app_rows(1)
    app_rows(1)
    few, found = read(head)
    assert found == 3
    head = app_rows(1000)  # read already
    _journal(db, 4000, _KINDS[:4])  # missed, of other kinds
    app_rows(1)
    many, found = read(head)
    assert found == 3
    assert many < few + 500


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
