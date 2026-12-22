"""A failed upgrade across these steps leaves the database at its starting version (#1460).

Each step once created its tables with ``executescript``, which commits the
ladder's transaction first, so the runner had nothing left to roll back.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest

from infra.database_migrations import MIGRATIONS, MigrationError, migrate_to_current

_V88 = """
    CREATE TABLE projects (id TEXT PRIMARY KEY);
    CREATE TABLE connections (id TEXT PRIMARY KEY, provider TEXT NOT NULL);
    CREATE TABLE vendor_accounts (id TEXT PRIMARY KEY, connection_id TEXT NOT NULL, state TEXT NOT NULL);
    CREATE TABLE project_vendor_accounts (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        provider TEXT NOT NULL, allowlist_json TEXT, default_account_id TEXT,
        revision INTEGER NOT NULL DEFAULT 0, switch_on_limit INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(project_id, provider)
    );
    INSERT INTO projects VALUES ('project');
    INSERT INTO connections VALUES ('connection', 'provider');
    INSERT INTO vendor_accounts VALUES ('account', 'connection', 'ready');
    INSERT INTO project_vendor_accounts VALUES ('project', 'provider', NULL, 'account', 3, 1);
"""
_V94 = "CREATE TABLE vendor_accounts (id TEXT PRIMARY KEY); INSERT INTO vendor_accounts VALUES ('account');"
_V118 = "CREATE TABLE threads (id TEXT PRIMARY KEY); INSERT INTO threads VALUES ('thread');"
_V122 = f"""
    CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE projects (id TEXT PRIMARY KEY);
    CREATE TABLE key_store_entries (
        name TEXT PRIMARY KEY, label TEXT, description TEXT, added_by_thread_id TEXT,
        added_by_name TEXT, created_at TEXT NOT NULL, set_at TEXT, value_ref TEXT
    );
    INSERT INTO settings VALUES ('tools', '{json.dumps({"mcpServers": {"App": {"command": "fixture"}}})}', 't');
"""


@pytest.mark.parametrize(
    ("version", "old_database", "migrated_rows"),
    [
        (88, _V88, "SELECT count(*) FROM provider_policies WHERE rollover=1 AND revision=3"),
        (94, _V94, "SELECT count(*) FROM sqlite_master WHERE name='vendor_account_billing_facts'"),
        (118, _V118, "SELECT count(*) FROM sqlite_master WHERE name='lesson_placement_checks'"),
        (122, _V122, "SELECT count(*) FROM connected_apps WHERE name='App'"),
    ],
    ids=["88-to-89", "94-to-95", "118-to-119", "122-to-123"],
)
def test_a_failure_after_the_step_changes_nothing_and_the_next_start_succeeds(
    monkeypatch, version, old_database, migrated_rows,
) -> None:
    step = MIGRATIONS[version]

    def failing_step(db):
        step(db)
        raise RuntimeError("synthetic failure after the step")

    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row  # as infra.database opens the startup connection
        db.executescript(old_database)
        db.execute(f"PRAGMA user_version={version}")
        db.commit()
        before = list(db.iterdump())

        with monkeypatch.context() as failing:
            failing.setitem(MIGRATIONS, version, failing_step)
            with pytest.raises(MigrationError, match="synthetic failure after the step"):
                migrate_to_current(db, version + 1)

        assert db.execute("PRAGMA user_version").fetchone()[0] == version
        assert list(db.iterdump()) == before

        assert migrate_to_current(db, version + 1).migrated
        assert db.execute("PRAGMA user_version").fetchone()[0] == version + 1
        assert db.execute(migrated_rows).fetchone()[0] == 1
