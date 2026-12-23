from __future__ import annotations

import sqlite3

from infra.database import initialize_schema
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import assert_upgrade_matches_fresh, upgraded_v041


def test_an_upgraded_bulletin_ledger_matches_a_fresh_install() -> None:
    assert_upgrade_matches_fresh("system_bulletins", "system_bulletin_identity")
    db = upgraded_v041()
    try:
        columns = {row[1] for row in db.execute("PRAGMA table_info(system_bulletins)")}
        assert {"delivery_id", "withdrawn_at"} <= columns
        db.execute(
            "INSERT INTO system_bulletins(id,source,state,delivered_at,updated_at) VALUES(?,?,?,?,?)",
            ("pending", "live", "pending", None, "now"),
        )
        assert db.execute("SELECT state FROM system_bulletins WHERE id='pending'").fetchone()[0] == "pending"
    finally:
        db.close()
