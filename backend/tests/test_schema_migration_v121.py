"""Schema 120 -> 121: action drafts are additive and idempotent."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_120_to_121_action_drafts import migrate_120_to_121
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, fresh_database, upgraded_v041


def _columns(db: sqlite3.Connection) -> list[str]:
    return [row[1] for row in db.execute("PRAGMA table_info(action_drafts)")]


def test_fresh_schema_has_the_table() -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        assert _columns(db) == [
            "id", "thread_id", "kind", "path", "target_json", "state",
            "recorded_revision", "recorded_at", "created_at", "sent_at", "external_id", "discarded_by",
        ]


def test_an_upgraded_database_has_the_fresh_table_and_keeps_threads() -> None:
    assert_upgrade_matches_fresh("action_drafts")
    with closing(upgraded_v041()) as db:
        assert [row[0] for row in db.execute("SELECT id FROM threads ORDER BY id")] == ["thread-1", "thread-2"]


@pytest.mark.parametrize("build", [fresh_database, upgraded_v041])
def test_kind_and_state_are_constrained(build) -> None:
    with closing(build()) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute(
            "INSERT INTO action_drafts (id,thread_id,kind,path,state,"
            "recorded_revision,recorded_at,created_at) VALUES ('ok','t','email','p','sending','r','t','t')"
        )
        for kind, state in (("sms", "open"), ("email", "queued")):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(
                    "INSERT INTO action_drafts (id,thread_id,kind,path,state,"
                    "recorded_revision,recorded_at,created_at) VALUES ('d','t',?,'p',?,'r','t','t')",
                    (kind, state),
                )
