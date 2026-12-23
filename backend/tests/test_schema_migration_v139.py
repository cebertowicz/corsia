"""Schema 138 -> 139: rules that run scripts, rebuilt in place with every row kept."""
from __future__ import annotations

import sqlite3

import pytest

from infra.database_migrations import migrate_to_current
from infra.event_rule_schema import EVENT_RULE_SCHEMA_SQL
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, database_shape, fresh_database, upgraded_v041, v041_database


_RUN_RULE = ('INSERT INTO event_rules (id,created_at,updated_at,scope,connector,event_type,action,"to",'
             "origin,created_by,authority_ref,script_id) "
             "VALUES (?, 'a','a','project:p','github','pr.merged','run_script',?,'agent:w','w','self',?)")


_DECISION = ("INSERT INTO event_route_decisions (at,event_id,connector,event_type,watch_event,rule_id,"
             "thread_id,outcome,via,run_input) VALUES ('b',?,'github','pr.merged','pr.merged','rule-1',"
             "'thread-1',?,'rule',?)")


def test_an_upgrade_keeps_routing_decisions_and_their_id_sequence():
    db = v041_database()
    db.execute(_DECISION, ("e1", "woke", None))
    db.execute(_DECISION, ("e2", "woke", None))
    db.execute("DELETE FROM event_route_decisions WHERE event_id='e2'")
    db.commit()
    migrate_to_current(db, SCHEMA_VERSION)
    rows = db.execute("SELECT id, event_id, outcome, run_input FROM event_route_decisions").fetchall()
    assert [tuple(row) for row in rows] == [(1, "e1", "woke", None)]
    # The id sequence carries over, so a new decision never reuses an old id.
    db.execute(_DECISION, ("e3", "queued", "{}"))
    assert db.execute("SELECT MAX(id) FROM event_route_decisions").fetchone()[0] == 3


@pytest.mark.parametrize("build", [fresh_database, upgraded_v041])
def test_only_a_script_schedule_may_have_no_next_run(build):
    db = build()
    insert = ("INSERT INTO automation_schedules (id,thread_id,scope_id,kind,spec,next_run_at,max_runs,"
              "created_by_actor,created_at,updated_at) VALUES (?,'w','p',?,?,NULL,1,'w','a','a')")
    db.execute(insert, ("s2", "script", "rules"))
    with pytest.raises(sqlite3.IntegrityError):  # a clock or cadence still needs its next run
        db.execute(insert, ("c", "cadence", "60"))


def test_storage_takes_a_run_script_rule_only_with_its_own_script():
    db = sqlite3.connect(":memory:")
    db.executescript(EVENT_RULE_SCHEMA_SQL)
    db.execute(_RUN_RULE, ("ok", "thread:w", "sched-1"))
    for rule_id, to, script in (("no-script", "thread:w", None), ("other", "thread:x", "sched-1")):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(_RUN_RULE, (rule_id, to, script))
    with pytest.raises(sqlite3.IntegrityError):  # a run's input is only ever on a queued row
        db.execute("INSERT INTO event_route_decisions (at,event_id,connector,event_type,watch_event,rule_id,"
                   "outcome,via,run_input) VALUES ('a','e','github','pr.merged','pr.merged','ok','ran',"
                   "'rule','{}')")


def test_a_v041_install_ends_where_a_fresh_install_starts(tmp_path):
    from infra.database import initialize_schema

    path = tmp_path / "corsia.db"
    v041_database(path).close()
    db = sqlite3.connect(path)
    assert initialize_schema(db) is False  # the call a start makes
    assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert database_shape(db) == database_shape(fresh_database())
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert not migrate_to_current(db, SCHEMA_VERSION).migrated
    db.close()
