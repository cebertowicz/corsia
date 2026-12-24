"""Schema 140 -> 141: rules that start workers, both tables rebuilt in place with every row kept."""
from __future__ import annotations

import sqlite3

import pytest

from infra.event_rule_schema import EVENT_RULE_SCHEMA_SQL
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, v041_database


_START = ("INSERT INTO event_rules (id,created_at,updated_at,scope,connector,event_type,action,\"to\","
          "origin,created_by,authority_ref,workflow_id,request_identity_fact) "
          "VALUES (?, 'a','a','project:p','qa','request','start_worker','thread:w','agent:w','w','self',?,?)")


_DECISION = ("INSERT INTO event_route_decisions (at,event_id,connector,event_type,watch_event,rule_id,"
             "thread_id,outcome,via,run_input,request_identity,worker_thread_id) VALUES ('b','e','qa',"
             "'request','request',?,'w',?,'rule',?,?,?)")


def test_an_upgrade_keeps_script_rules_and_their_queued_runs():
    db = v041_database()
    db.execute("INSERT INTO event_rules (id,created_at,updated_at,scope,connector,event_type,action,\"to\","
               "origin,created_by,authority_ref,script_id) VALUES ('r2','a','a','project:p','github','pr.merged',"
               "'run_script','thread:w','agent:w','w','self','s1')")
    db.execute(_DECISION, ("r2", "queued", '{"event":{}}', None, None))
    db.commit()
    migrate_to_current(db, SCHEMA_VERSION)
    rules = db.execute("SELECT id, action, script_id, workflow_id FROM event_rules ORDER BY id").fetchall()
    assert [tuple(row) for row in rules] == [("r2", "run_script", "s1", None), ("rule-1", "deliver", None, None)]
    decision = db.execute("SELECT outcome, run_input, worker_thread_id FROM event_route_decisions").fetchall()
    assert [tuple(row) for row in decision] == [("queued", '{"event":{}}', None)]


def test_storage_takes_a_start_worker_rule_only_with_its_workflow_and_identity_fact():
    db = sqlite3.connect(":memory:")
    db.executescript(EVENT_RULE_SCHEMA_SQL)
    db.execute(_START, ("ok", "flow", "request"))
    for rule_id, workflow, fact in (("no-flow", None, "request"), ("no-fact", "flow", None)):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(_START, (rule_id, workflow, fact))
    for outcome in ("returned", "held"):  # an input rides only a queued or started row
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO event_route_decisions (at,event_id,connector,event_type,watch_event,"
                       "rule_id,outcome,via,run_input) VALUES ('a','e','qa','request','request','ok',?,"
                       "'rule','{}')", (outcome,))


def test_an_upgrade_keeps_a_worker_start_and_matches_a_fresh_install():
    assert_upgrade_matches_fresh("event_rules", "event_route_decisions")
    db = v041_database()
    db.execute(_START, ("w1", "flow", "request"))
    db.execute(_DECISION, ("w1", "started", "{}", "pr-1@a1", "child"))
    db.commit()
    migrate_to_current(db, SCHEMA_VERSION)
    rule = db.execute("SELECT action, workflow_id, request_identity_fact FROM event_rules WHERE id='w1'").fetchone()
    assert tuple(rule) == ("start_worker", "flow", "request")
    decision = db.execute("SELECT outcome, request_identity, worker_thread_id FROM event_route_decisions").fetchone()
    assert tuple(decision) == ("started", "pr-1@a1", "child")
