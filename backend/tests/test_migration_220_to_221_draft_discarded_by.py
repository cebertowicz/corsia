"""Schema 220 -> 221: ``action_drafts.discarded_by`` by ADD COLUMN, with the acknowledgements' foreign key intact."""
import sqlite3

import pytest

from infra.action_drafts_schema import ACTION_DRAFTS_SCHEMA_SQL
from infra.activity_draft_ack_schema import ACTIVITY_DRAFT_ACK_SCHEMA_SQL
from infra.database_migrations import MIGRATIONS
from infra.migration_220_to_221_draft_discarded_by import migrate_220_to_221
from infra.schema import SCHEMA_VERSION

_NEW_COLUMN = ",\n        discarded_by      TEXT CHECK (discarded_by IN ('person', 'agent'))"


def _version_220() -> sqlite3.Connection:
    old = ACTION_DRAFTS_SCHEMA_SQL.replace(_NEW_COLUMN, "")
    assert old != ACTION_DRAFTS_SCHEMA_SQL
    db = sqlite3.connect(":memory:")
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("CREATE TABLE threads (id TEXT PRIMARY KEY)")
    db.execute("INSERT INTO threads(id) VALUES ('t')")
    db.executescript(old)
    db.executescript(ACTIVITY_DRAFT_ACK_SCHEMA_SQL)
    assert "discarded_by" not in {row[1] for row in db.execute("PRAGMA table_info(action_drafts)")}
    for state in ("open", "sending", "sent", "discarded"):
        db.execute("INSERT INTO action_drafts(id,thread_id,kind,path,state,recorded_revision,recorded_at,created_at)"
                   " VALUES (?,'t','email',?,?,'r','now','now')", (state, f"{state}.md", state))
    db.execute("INSERT INTO activity_draft_acknowledgements(user_id,draft_id) VALUES ('u','sending')")
    db.execute("INSERT INTO activity_draft_acknowledgements(user_id,draft_id) VALUES ('u','discarded')")
    db.commit()
    return db


def test_the_step_is_registered_and_the_version_is_current():
    assert MIGRATIONS[220] is migrate_220_to_221
    assert SCHEMA_VERSION == 221


def test_column_added_old_discarded_rows_read_person_and_others_stay_null():
    db = _version_220()
    before = {row[0]: tuple(row) for row in db.execute(
        "SELECT id,thread_id,kind,path,target_json,state,recorded_revision,recorded_at,created_at,sent_at,external_id"
        " FROM action_drafts")}
    migrate_220_to_221(db)
    db.commit()
    assert "discarded_by" in {row[1] for row in db.execute("PRAGMA table_info(action_drafts)")}
    assert dict(db.execute("SELECT id, discarded_by FROM action_drafts")) == {
        "open": None, "sending": None, "sent": None, "discarded": "person"}
    after = {row[0]: tuple(row) for row in db.execute(
        "SELECT id,thread_id,kind,path,target_json,state,recorded_revision,recorded_at,created_at,sent_at,external_id"
        " FROM action_drafts")}
    assert after == before


def test_acknowledgement_rows_and_foreign_key_survive():
    db = _version_220()
    migrate_220_to_221(db)
    db.commit()
    assert sorted(db.execute("SELECT user_id, draft_id FROM activity_draft_acknowledgements")) == [
        ("u", "discarded"), ("u", "sending")]
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert [row[2] for row in db.execute("PRAGMA foreign_key_list(activity_draft_acknowledgements)")] == ["action_drafts"]


def test_the_new_column_only_accepts_person_or_agent():
    db = _version_220()
    migrate_220_to_221(db)
    db.execute("UPDATE action_drafts SET discarded_by='agent' WHERE id='open'")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE action_drafts SET discarded_by='robot' WHERE id='open'")


def test_rerunning_the_step_changes_nothing():
    db = _version_220()
    migrate_220_to_221(db)
    db.execute("UPDATE action_drafts SET state='discarded', discarded_by='agent' WHERE id='open'")
    migrate_220_to_221(db)
    assert db.execute("SELECT discarded_by FROM action_drafts WHERE id='open'").fetchone()[0] == "agent"


def test_a_database_with_no_drafts_table_is_left_alone():
    db = sqlite3.connect(":memory:")
    migrate_220_to_221(db)
    assert db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0


def test_the_fresh_schema_has_the_same_column():
    db = sqlite3.connect(":memory:")
    db.executescript(ACTION_DRAFTS_SCHEMA_SQL)
    assert "discarded_by" in {row[1] for row in db.execute("PRAGMA table_info(action_drafts)")}
