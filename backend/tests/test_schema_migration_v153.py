"""Schema 152 -> 153: existing rules become route rules."""
from __future__ import annotations

import sqlite3

import pytest

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.event_rule_schema import EVENT_RULE_SCHEMA_SQL
from infra.migration_140_to_141_worker_starts import migrate_140_to_141
from infra.migration_152_to_153_observe_rules import migrate_152_to_153
from events.observe_rules import sync_shipped_rules
from infra.schema import SCHEMA_VERSION
from tests.test_schema_migration_v141 import _V140
from tests.v041_database import assert_upgrade_matches_fresh, fresh_database, upgraded_v041, v041_database

_OBJECTS = (
    "SELECT type,name,sql FROM sqlite_master WHERE tbl_name IN ('event_rules','event_route_decisions') "
    "ORDER BY name"
)


def _v148() -> sqlite3.Connection:
    """The 148 shape of both tables, with a route rule and its decision, from the 140 fixture."""
    db = sqlite3.connect(":memory:")
    db.executescript(_V140)
    db.execute("BEGIN")
    migrate_140_to_141(db)
    db.commit()
    return db


def test_an_upgrade_keeps_route_rules_and_their_decisions():
    db = v041_database()
    db.execute(
        "INSERT INTO event_route_decisions (at,event_id,connector,event_type,watch_event,rule_id,thread_id,outcome,via) "
        "VALUES ('2026-01-02','e1','github','push','push','rule-1','thread-1','woke','rule')"
    )
    db.commit()
    migrate_to_current(db, SCHEMA_VERSION)

    assert_upgrade_matches_fresh("event_rules", "event_route_decisions")
    rules = db.execute('SELECT id, kind, event_type, action, "to", tool, item_type FROM event_rules').fetchall()
    assert [tuple(row) for row in rules] == [("rule-1", "route", "push", "deliver", "thread:thread-1", None, None)]
    assert [tuple(row) for row in db.execute("SELECT event_id, rule_id FROM event_route_decisions")] == [("e1", "rule-1")]


def test_storage_ties_each_kind_to_its_own_fields_and_global_scope_to_a_shipped_rule_set():
    db = sqlite3.connect(":memory:")
    db.executescript(EVENT_RULE_SCHEMA_SQL)
    observe = ("INSERT INTO event_rules (id,created_at,updated_at,kind,scope,connector,origin,created_by,"
               "authority_ref,tool,argv_prefix,item_type) VALUES (?, 'a','a','observe',?,'github',?,'w',"
               "'self',?,?,?)")
    db.execute(observe, ("ok", "project:p", "agent:w", "bash", '["gh","pr","create"]', "pull-request"))
    db.execute(observe, ("set", "global", "rule_set:github@1", "bash", '["gh"]', "pull-request"))
    for scope, origin, tool, prefix, item in (
        ("global", "agent:w", "bash", '["gh"]', "pull-request"),   # global is a rule set's alone
        ("project:p", "agent:w", None, '["gh"]', "pull-request"),  # an observe rule names its tool
        ("project:p", "agent:w", "bash", '["gh"]', None),          # and its artifact type
        ("project:p", "agent:w", "bash", None, "pull-request"),    # and a prefix
        ("project:p", "agent:w", "bash", "[]", "pull-request"),    # with a leading argument
    ):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(observe, ("bad", scope, origin, tool, prefix, item))
    with pytest.raises(sqlite3.IntegrityError):  # a route rule keeps its event type, action and recipient
        db.execute("INSERT INTO event_rules (id,created_at,updated_at,scope,connector,origin,created_by,"
                   "authority_ref) VALUES ('route','a','a','project:p','github','agent:w','w','self')")


def test_an_upgraded_install_gets_the_shipped_observe_rules_a_fresh_one_gets():
    db, fresh = upgraded_v041(), fresh_database()
    for connection in (db, fresh):
        sync_shipped_rules(connection)
        assert [row[0] for row in connection.execute("SELECT id FROM event_rules WHERE kind='observe' ORDER BY id")] == [
            "ruleset_github_mcp_pr_create", "ruleset_github_pr_create"]
    assert_upgrade_matches_fresh()
    assert not migrate_to_current(db, SCHEMA_VERSION).migrated
