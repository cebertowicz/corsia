"""Schema 140 -> 141: rules that start workers, both tables rebuilt in place with every row kept."""
from __future__ import annotations

import sqlite3

import pytest

from infra.event_rule_schema import EVENT_RULE_SCHEMA_SQL
from infra.migration_140_to_141_worker_starts import migrate_140_to_141
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, v041_database

_OBJECTS = (
    "SELECT type,name,sql FROM sqlite_master WHERE tbl_name IN ('event_rules','event_route_decisions') "
    "ORDER BY name"
)

# The 140 shape, reduced to the columns and checks the rebuild must carry or widen. The comment
# holds a ';', as the real DDL's comments may.
_V140 = """
    CREATE TABLE event_rules (
        id TEXT PRIMARY KEY NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1, scope TEXT NOT NULL, connector TEXT NOT NULL,
        event_type TEXT NOT NULL, "match" TEXT NOT NULL DEFAULT '[]',
        action TEXT NOT NULL CHECK (action IN ('deliver', 'drop', 'run_script')), "to" TEXT NOT NULL,
        mode TEXT, note TEXT, origin TEXT NOT NULL, created_by TEXT NOT NULL,
        authority_ref TEXT NOT NULL,
        -- run_script: the writer's own schedule; never a worker
        script_id TEXT CHECK ((action = 'run_script') = (script_id IS NOT NULL)));
    CREATE INDEX idx_event_rules_type ON event_rules(connector, event_type, enabled, scope, created_at);
    CREATE INDEX idx_event_rules_scope ON event_rules(scope, created_at);
    CREATE TABLE event_route_decisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, event_id TEXT NOT NULL,
        connector TEXT NOT NULL, event_type TEXT NOT NULL, watch_event TEXT NOT NULL,
        artifact_integration TEXT, artifact_type TEXT, artifact_external_id TEXT,
        rule_id TEXT NOT NULL, thread_id TEXT,
        outcome TEXT NOT NULL CHECK (outcome IN ('woke','digested','dropped','held','dead_lettered',
            'ended','duplicate','queued','running','ran','failed','skipped')),
        via TEXT NOT NULL, reason TEXT,
        run_input TEXT CHECK (run_input IS NULL OR (outcome = 'queued' AND json_valid(run_input))));
    CREATE INDEX idx_event_route_decisions_rule ON event_route_decisions(rule_id, thread_id, outcome, at);
    CREATE INDEX idx_event_route_decisions_event ON event_route_decisions(event_id);
    CREATE INDEX idx_event_route_decisions_artifact ON event_route_decisions(artifact_external_id, at);
    CREATE INDEX idx_event_route_decisions_at ON event_route_decisions(at);
    CREATE INDEX idx_event_route_decisions_runs ON event_route_decisions(outcome, id);
    CREATE TABLE automation_schedules (id TEXT PRIMARY KEY, kind TEXT NOT NULL, spec TEXT NOT NULL,
        next_run_at TEXT);
    INSERT INTO event_rules (id,created_at,updated_at,scope,connector,event_type,action,"to",mode,note,
        origin,created_by,authority_ref,script_id) VALUES
        ('r1','a','a','project:p','github','pr.merged','deliver','thread:w','wake','follow up','agent:w','w','self',NULL),
        ('r2','a','a','project:p','github','pr.merged','run_script','thread:w',NULL,NULL,'agent:w','w','self','s1');
    INSERT INTO event_route_decisions (at,event_id,connector,event_type,watch_event,rule_id,thread_id,
        outcome,via,run_input) VALUES
        ('a','e1','github','pr.merged','pr.merged','r1','w','woke','rule',NULL),
        ('a','e1','github','pr.merged','pr.merged','r2','w','queued','rule','{"event":{}}');
    INSERT INTO automation_schedules VALUES ('s1','script','rules',NULL), ('s2','script','3600','b'),
        ('c1','cadence','rules','b');
"""

_START = ("INSERT INTO event_rules (id,created_at,updated_at,scope,connector,event_type,action,\"to\","
          "origin,created_by,authority_ref,workflow_id,request_identity_fact) "
          "VALUES (?, 'a','a','project:p','qa','request','start_worker','thread:w','agent:w','w','self',?,?)")


def _v140() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.executescript(_V140)
    return db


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
