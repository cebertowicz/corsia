"""Schema v16: a settled watch is history, waits are indexed, stale expiries end.

Through v15 the watch dedupe index covered every status, so a condition whose
watch had already resolved could never be armed again: the lookup returned that
terminal row and the task waited on something nothing would ever resolve. The
migration replaces the index with one that holds only while a watch is armed,
adds the two thread indexes a wait reads, and cancels the expiry continuations
of watches that had already settled before every settling write began cancelling
its own.
"""

from __future__ import annotations

import sqlite3

import pytest
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import upgraded_v041, v041_database

_CHECKS = "github.check_suite.completed"
_ARMED = (
    "INSERT INTO expected_event_watches "
    "(id,owner_thread_id,artifact_external_id,condition_type,condition_value,"
    " expected_event,status,armed_at,created_at,updated_at) "
    "VALUES (?,'owner',?,'event','ci.complete',?,?,'t','t','t')"
)


def test_fresh_schema_is_current_version() -> None:
    from infra.schema import SCHEMA_VERSION

    assert SCHEMA_VERSION == 235


def test_a_settled_condition_can_be_waited_on_again_and_a_live_one_still_cannot() -> None:
    # The key names the artifact in full: SQLite never counts two empty columns as equal.
    armed = _ARMED.replace("(id,", "(artifact_integration,artifact_type,id,").replace("VALUES (", "VALUES ('github','pull_request',")
    db = v041_database()
    try:
        db.execute(armed, ("watch-done", "pr-7", _CHECKS, "resolved"))
        db.execute(armed, ("watch-open", "pr-8", _CHECKS, "armed"))
        db.commit()
        migrate_to_current(db, SCHEMA_VERSION)

        # The settled watch's condition is free again.
        db.execute(armed, ("watch-again", "pr-7", _CHECKS, "armed"))
        # A different terminating event on the same artifact is its own wait.
        db.execute(armed, ("watch-deploy", "pr-8", "github.deployment_status", "armed"))

        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            db.execute(armed, ("watch-duplicate", "pr-8", _CHECKS, "armed"))
    finally:
        db.close()


def test_the_wait_reads_have_their_indexes() -> None:
    db = upgraded_v041()
    try:
        names = {row["name"] for row in db.execute("PRAGMA index_list('plan_nodes')")}

        assert {"idx_plan_nodes_spawned_thread", "idx_plan_nodes_executor_thread"} <= names
    finally:
        db.close()
