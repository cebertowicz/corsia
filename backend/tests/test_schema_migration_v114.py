"""Schema 113 -> 114 durable Update operation migration."""

from __future__ import annotations

import sqlite3

from infra.database_migrations import migrate_to_current
from infra.doc_feedback_schema import DOC_FEEDBACK_SCHEMA_SQL
from infra.migration_46_to_47_guidance_manifests import _GUIDANCE_47_DDL
from infra.schema import SCHEMA_VERSION
from infra.settings_schema import SETTINGS_SCHEMA_SQL
from keep_migration_fixture import add_registry_tables
from tests.v041_database import v041_database


def test_an_upgrade_leaves_an_older_restart_request_without_update_details() -> None:
    connection = v041_database()
    connection.execute("INSERT INTO self_restart_requests (id,status,requested_at) VALUES ('operation','complete','now')")
    connection.commit()
    result = migrate_to_current(connection, SCHEMA_VERSION)
    row = connection.execute(
        "SELECT kind,trigger,target_version,drain_total,failure_code,"
        "failure_detail,conductor_told_at,changes,outcome_seen_at FROM self_restart_requests"
    ).fetchone()
    assert result.migrated is True
    assert tuple(row) == (None, None, None, None, None, None, None, None, None)
