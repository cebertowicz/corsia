from __future__ import annotations

import json
import sqlite3

import pytest

from connections.app_lifecycle import (
    approve_proposal,
    create_app,
    create_pending_app,
    decline_proposal,
    propose_config,
    replace_reach,
)
from connections.app_reach import (
    AppNameOverlapError,
    AppProposalExpiredError,
    AppRevisionConflictError,
    app_reaches_thread,
    get_app,
    get_reach,
)
from infra.database import initialize_schema


def _db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    initialize_schema(db)
    for project_id in ("a", "b", "deleted"):
        db.execute(
            "INSERT INTO projects(id,name,created_at,updated_at) VALUES (?,?,?,?)",
            (project_id, project_id, "t", "t"),
        )
    thread_projects: tuple[tuple[str, str | None], ...] = (
        ("a-thread", "a"), ("b-thread", "b"), ("outside", None), ("gone", "deleted")
    )
    for thread_id, thread_project_id in thread_projects:
        db.execute(
            "INSERT INTO threads(id,user_id,project_id,created_at,updated_at) VALUES (?,?,?,?,?)",
            (thread_id, "person", thread_project_id, "t", "t"),
        )
    db.execute(
        "INSERT INTO threads(id,user_id,project_id,parent_thread_id,created_at,updated_at) VALUES (?,?,?,?,?,?)",
        ("b-child-of-a", "person", "b", "a-thread", "t", "t"),
    )
    db.commit()
    return db


def test_server_resolved_reach_fails_closed_for_missing_projects() -> None:
    db = _db()
    all_app = create_app("All", {}, {"mode": "all", "project_ids": [], "outside_projects": False}, db=db)
    selected = create_app(
        "Selected", {}, {"mode": "selected", "project_ids": ["a"], "outside_projects": True}, db=db
    )
    db.execute("DELETE FROM projects WHERE id='deleted'")
    db.commit()

    assert app_reaches_thread(all_app["id"], "a-thread", db=db)
    assert app_reaches_thread(all_app["id"], "outside", db=db)
    assert app_reaches_thread(selected["id"], "a-thread", db=db)
    assert app_reaches_thread(selected["id"], "outside", db=db)
    assert get_app(selected["id"], db=db)["config"] == {}
    assert not app_reaches_thread(selected["id"], "b-thread", db=db)
    assert not app_reaches_thread(selected["id"], "b-child-of-a", db=db)
    assert not app_reaches_thread(all_app["id"], "gone", db=db)
    assert not app_reaches_thread(selected["id"], "gone", db=db)


def test_name_overlap_is_checked_per_project_and_outside_scope() -> None:
    db = _db()
    create_app("GitHub", {}, {"mode": "selected", "project_ids": ["a"], "outside_projects": False}, db=db)
    create_app("GitHub", {}, {"mode": "selected", "project_ids": ["b"], "outside_projects": False}, db=db)

    with pytest.raises(AppNameOverlapError) as project_conflict:
        create_app("GitHub", {}, {"mode": "selected", "project_ids": ["a"], "outside_projects": False}, db=db)
    assert project_conflict.value.scope == "a"

    create_app("Calendar", {}, {"mode": "selected", "project_ids": [], "outside_projects": True}, db=db)
    with pytest.raises(AppNameOverlapError) as outside_conflict:
        create_app("Calendar", {}, {"mode": "all", "project_ids": [], "outside_projects": False}, db=db)
    assert outside_conflict.value.scope == "outside_projects"


def test_reach_replace_is_revision_checked_and_atomic() -> None:
    db = _db()
    app = create_app("GitHub", {}, {"mode": "selected", "project_ids": ["a"], "outside_projects": False}, db=db)

    with pytest.raises(AppRevisionConflictError):
        replace_reach(
            app["id"], {"mode": "selected", "project_ids": ["b"], "outside_projects": False},
            expected_revision=2, db=db,
        )
    assert get_reach(app["id"], db=db) == {"mode": "selected", "project_ids": ["a"], "outside_projects": False}

    db.execute(
        "CREATE TRIGGER fail_reach_insert BEFORE INSERT ON connected_app_reach "
        "WHEN NEW.project_id='b' BEGIN SELECT RAISE(ABORT, 'injected'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="injected"):
        replace_reach(
            app["id"], {"mode": "selected", "project_ids": ["b"], "outside_projects": False},
            expected_revision=1, db=db,
        )
    assert get_reach(app["id"], db=db) == {"mode": "selected", "project_ids": ["a"], "outside_projects": False}
    assert db.execute("SELECT revision FROM connected_apps WHERE id=?", (app["id"],)).fetchone()[0] == 1


def _digest_for(db: sqlite3.Connection, thread_id: str) -> tuple[str, list[dict]]:
    """What one chat reads from the journal since its first turn."""
    from infra.passive_digest import build_digest
    from infra.passive_relevant import relevant_changes

    row = db.execute(
        "SELECT user_id,project_id FROM threads WHERE id=?", (thread_id,)
    ).fetchone()
    through = db.execute(
        "SELECT COALESCE(MAX(seq),0) FROM context_change_journal"
    ).fetchone()[0]
    rows, overflow = relevant_changes(
        db, thread_id=thread_id, user_id=row["user_id"], project_id=row["project_id"],
        after=0, through=through,
    )
    return build_digest(rows, overflow=overflow, clock=None)


def test_reach_change_notifies_only_threads_whose_app_availability_changes() -> None:
    db = _db()
    app = create_app("GitHub", {}, {"mode": "all", "project_ids": [], "outside_projects": False}, db=db)
    db.execute("DELETE FROM context_change_journal")
    db.commit()

    replace_reach(
        app["id"], {"mode": "selected", "project_ids": ["b"], "outside_projects": False},
        expected_revision=1, db=db,
    )

    for thread_id in ("a-thread", "b-child-of-a", "gone", "outside"):
        _content, events = _digest_for(db, thread_id)
        assert len(events) == 1, thread_id
        assert events[0]["summary"] == "GitHub: availability changed", thread_id
        assert events[0]["details"]["path"] == f"connected_apps/{app['id']}", thread_id
    _content, events = _digest_for(db, "b-thread")
    assert events == []


def test_app_state_notices_collapse_to_the_latest_state_per_delivery() -> None:
    from connections.app_notices import append_app_notice

    db = _db()
    app = create_app(
        "GitHub", {}, {"mode": "selected", "project_ids": ["a"], "outside_projects": False}, db=db,
    )
    db.execute("DELETE FROM context_change_journal")
    db.commit()
    append_app_notice(app["id"], "GitHub: working", db=db, state="working")
    append_app_notice(app["id"], "GitHub: failed", db=db, state="failed")

    _content, events = _digest_for(db, "a-thread")

    assert len(events) == 1
    assert events[0]["summary"] == "GitHub: failed"
    assert events[0]["details"]["state"] == "failed"


def _announce_with_chat_count(chat_count: int) -> tuple[int, int]:
    """Announce one state change over ``chat_count`` chats; return (rows written, statements)."""
    from connections.app_notices import append_app_notice

    db = _db()
    for index in range(chat_count):
        db.execute(
            "INSERT INTO threads(id,user_id,project_id,created_at,updated_at) VALUES (?,?,?, 't','t')",
            (f"busy-{index}", "person", "a"),
        )
    db.commit()
    app = create_app(
        "GitHub", {}, {"mode": "all", "project_ids": [], "outside_projects": False}, db=db,
    )
    db.execute("DELETE FROM context_change_journal")
    db.commit()
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        append_app_notice(app["id"], "GitHub: working", db=db, state="working")
    finally:
        db.set_trace_callback(None)
    rows = db.execute("SELECT COUNT(*) FROM context_change_journal").fetchone()[0]
    return rows, len(statements)


def test_one_state_change_writes_one_row_whatever_the_chat_count() -> None:
    small_rows, small_statements = _announce_with_chat_count(5)
    large_rows, large_statements = _announce_with_chat_count(200)

    assert (small_rows, large_rows) == (1, 1)
    assert small_statements == large_statements


def test_a_chat_the_app_does_not_reach_gets_nothing() -> None:
    from connections.app_notices import append_app_notice

    db = _db()
    app = create_app(
        "GitHub", {}, {"mode": "selected", "project_ids": ["a"], "outside_projects": False}, db=db,
    )
    db.execute("DELETE FROM context_change_journal")
    db.commit()
    append_app_notice(app["id"], "GitHub: working", db=db, state="working")

    _content, events = _digest_for(db, "b-thread")

    assert events == []


def test_an_older_row_still_concerns_a_chat_when_a_newer_one_does_not() -> None:
    from connections.app_notices import append_app_notice

    db = _db()
    app = create_app(
        "GitHub", {}, {"mode": "selected", "project_ids": ["a"], "outside_projects": False}, db=db,
    )
    db.execute("DELETE FROM context_change_journal")
    db.commit()
    replace_reach(
        app["id"], {"mode": "selected", "project_ids": ["b"], "outside_projects": False},
        expected_revision=1, db=db,
    )
    append_app_notice(app["id"], "GitHub: working", db=db, state="working")

    _content, events = _digest_for(db, "a-thread")

    assert len(events) == 1
    assert events[0]["summary"] == "GitHub: availability changed"


def test_an_old_per_chat_row_and_a_new_app_row_give_one_note() -> None:
    from connections.app_notices import append_app_notice
    from infra.passive_changes import append_thread_context_note

    db = _db()
    app = create_app(
        "GitHub", {}, {"mode": "selected", "project_ids": ["a"], "outside_projects": False}, db=db,
    )
    db.execute("DELETE FROM context_change_journal")
    db.commit()
    append_thread_context_note(
        db, thread_id="a-thread", summary="GitHub: working",
        details={"path": f"connected_apps/{app['id']}", "app_id": app["id"], "state": "working"},
    )
    append_app_notice(app["id"], "GitHub: failed", db=db, state="failed")

    _content, events = _digest_for(db, "a-thread")

    assert len(events) == 1
    assert events[0]["summary"] == "GitHub: failed"
    assert events[0]["details"]["state"] == "failed"


def test_a_handed_off_app_note_carries_the_per_chat_shape() -> None:
    from connections.app_notices import append_app_notice

    db = _db()
    app = create_app(
        "GitHub", {}, {"mode": "selected", "project_ids": ["a"], "outside_projects": False}, db=db,
    )
    db.execute("DELETE FROM context_change_journal")
    db.commit()
    append_app_notice(app["id"], "GitHub: working", db=db, state="working")

    _content, events = _digest_for(db, "a-thread")

    assert len(events) == 1
    event = events[0]
    assert event["object_kind"] == "thread_context"
    assert event["object_id"] == "a-thread"
    assert event["summary"] == "GitHub: working"
    assert event["details"] == {
        "path": f"connected_apps/{app['id']}", "app_id": app["id"], "state": "working",
    }


def test_a_busy_app_the_chat_cannot_use_does_not_push_out_a_note_it_is_owed() -> None:
    from connections.app_notices import append_app_notice

    db = _db()
    mine = create_app(
        "Mine", {}, {"mode": "selected", "project_ids": ["a"], "outside_projects": False}, db=db,
    )
    other = create_app(
        "Other", {}, {"mode": "selected", "project_ids": ["b"], "outside_projects": False}, db=db,
    )
    db.execute("DELETE FROM context_change_journal")
    db.commit()
    append_app_notice(mine["id"], "Mine: failed", db=db, state="failed")
    for index in range(300):
        append_app_notice(other["id"], f"Other: state {index}", db=db, state="working")

    _content, events = _digest_for(db, "a-thread")

    assert [event["summary"] for event in events] == ["Mine: failed"]
    _content, events = _digest_for(db, "b-thread")
    assert [event["summary"] for event in events] == ["Other: state 299"]

    # 300 rows that do not concern this chat must not set the overflow flag.
    from infra.passive_relevant import relevant_changes

    through = db.execute("SELECT COALESCE(MAX(seq),0) FROM context_change_journal").fetchone()[0]
    _rows, overflow = relevant_changes(
        db, thread_id="a-thread", user_id="person", project_id="a", after=0, through=through,
    )
    assert overflow is False


_REACHES_A = {"mode": "selected", "project_ids": ["a"], "outside_projects": False}


@pytest.mark.parametrize("damaged", [
    "not json",
    "[]",
    json.dumps({"reach_before": {"mode": "?"}, "reach_after": _REACHES_A}),
    json.dumps({"reach_before": None, "reach_after": {"mode": "?"}}),
], ids=["not json", "not an object", "unreadable before", "unreadable after"])
def test_a_damaged_app_row_is_logged_and_hides_no_older_note(caplog, damaged: str) -> None:
    from connections.app_notices import append_app_notice

    db = _db()
    app = create_app("GitHub", {}, _REACHES_A, db=db)
    db.execute("DELETE FROM context_change_journal")
    append_app_notice(app["id"], "GitHub: working", db=db, state="working")
    row = db.execute(
        "INSERT INTO context_change_journal(object_kind,object_id,change_kind,summary,details_json,created_at) "
        "VALUES ('connected_app',?,'updated','damaged',?,'t')", (app["id"], damaged),
    )
    db.commit()

    content, events = _digest_for(db, "a-thread")

    assert len(events) == 1 and "GitHub: working" in content and "damaged" not in content
    assert f"row {row.lastrowid} can't be read" in caplog.text


def test_chats_that_had_a_deleted_app_still_read_removed() -> None:
    from connections.app_lifecycle import delete_app

    db = _db()
    app = create_app(
        "GitHub", {}, {"mode": "selected", "project_ids": ["a"], "outside_projects": False}, db=db,
    )
    db.execute("DELETE FROM context_change_journal")
    db.commit()
    delete_app(app["id"], remove_keys=False, db=db)

    _content, events = _digest_for(db, "a-thread")
    assert len(events) == 1
    assert events[0]["summary"] == "GitHub: removed"
    _content, events = _digest_for(db, "b-thread")
    assert events == []


def test_expired_proposals_are_read_as_expired_and_lazily_declined() -> None:
    db = _db()
    db.execute("UPDATE threads SET title='Planning' WHERE id='a-thread'")
    db.commit()
    reach = {"mode": "selected", "project_ids": ["a"], "outside_projects": False}
    proposal = create_pending_app("New", {"command": "new"}, reach, actor_thread_id="a-thread", db=db)
    db.execute("UPDATE connected_apps SET state_since='2000-01-01T00:00:00' WHERE id=?", (proposal["id"],))
    db.commit()

    assert get_app(proposal["id"], db=db)["state"] == "expired"
    with pytest.raises(
        AppProposalExpiredError,
        match="This request expired after seven days. Ask Planning to send it again.",
    ):
        approve_proposal(proposal["id"], db=db)
    assert db.execute("SELECT 1 FROM connected_apps WHERE id=?", (proposal["id"],)).fetchone() is None
    audit = db.execute(
        "SELECT actor_kind,action FROM connected_app_audit WHERE app_id=?", (proposal["id"],)
    ).fetchone()
    assert tuple(audit) == ("system", "expire")

    app = create_app("Existing", {"command": "old"}, reach, db=db)
    propose_config(app["id"], {"command": "new"}, actor_thread_id="a-thread", expected_revision=1, db=db)
    db.execute("UPDATE connected_apps SET state_since='2000-01-01T00:00:00' WHERE id=?", (app["id"],))
    db.commit()

    declined = decline_proposal(app["id"], db=db)
    assert declined["state"] == "disconnected"
    assert declined["config"] == {"command": "old"}
    audit = db.execute(
        "SELECT actor_kind,action FROM connected_app_audit WHERE app_id=? ORDER BY rowid DESC", (app["id"],)
    ).fetchone()
    assert tuple(audit) == ("system", "expire")
