"""Schema 161 preserves rules while separating self-caused event identities."""
import sqlite3

import pytest

from infra.event_rule_schema import EVENT_RULE_SCHEMA_SQL
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_SQL, SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, v041_database


def test_only_a_shell_rule_carries_a_command_prefix_after_an_upgrade():
    insert = ("INSERT INTO event_rules (id,created_at,updated_at,kind,scope,connector,origin,created_by,"
              "authority_ref,tool,argv_prefix,item_type) VALUES (?, 'a','a','observe','project:p','github',"
              "'agent:a','a','self',?,?, 'pull-request')")
    db = v041_database()
    db.execute(insert, ("shell", "bash", '["gh"]'))
    db.commit()
    migrate_to_current(db, SCHEMA_VERSION)
    db.execute(insert, ("app", "create_pull_request", None))
    rules = db.execute("SELECT id,tool,argv_prefix FROM event_rules WHERE kind='observe' ORDER BY id")
    assert [tuple(row) for row in rules] == [("app", "create_pull_request", None), ("shell", "bash", '["gh"]')]
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(insert, ("bad", "create_pull_request", '["gh"]'))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(insert, ("bare", "bash", None))
    db.execute("INSERT INTO self_caused_events VALUES ('github','issue_comment:1','a','2026-01-01')")
    assert_upgrade_matches_fresh("event_rules", "event_route_decisions", "self_caused_events")
