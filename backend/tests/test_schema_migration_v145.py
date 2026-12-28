"""Schema 144 -> 145: a connected account's non-secret server settings, for mail hosts."""

from __future__ import annotations

import sqlite3

import pytest

from infra.database import initialize_schema
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import fresh_database, upgraded_v041, v041_database


def _columns(db: sqlite3.Connection) -> set[str]:
    return {str(row[1]) for row in db.execute("PRAGMA table_info(connected_accounts)")}


def _insert_google(db: sqlite3.Connection) -> None:
    db.execute(
        "INSERT INTO connected_accounts (id, provider, provider_subject, address, capabilities_json, state, "
        "reach_mode, outside_projects, credential_key, cursor_json, created_by_kind, created_by_id, created_at, updated_at) "
        "VALUES ('a1','google','sub','a@example.com','[\"mail\"]','connected','all',0,'k','{}','person','p','t','t')"
    )


def test_a_fresh_schema_has_the_column() -> None:
    db = sqlite3.connect(":memory:")
    initialize_schema(db)
    assert "endpoints_json" in _columns(db)


def test_an_upgrade_keeps_an_account_without_endpoints() -> None:
    db = v041_database()
    _insert_google(db)
    db.commit()
    migrate_to_current(db, SCHEMA_VERSION)
    row = db.execute("SELECT address, endpoints_json FROM connected_accounts").fetchone()
    assert (row["address"], row["endpoints_json"]) == ("a@example.com", None)


@pytest.mark.parametrize("build", [fresh_database, upgraded_v041])
def test_the_column_accepts_json_and_refuses_anything_else(build) -> None:
    db = build()
    _insert_google(db)
    db.execute("UPDATE connected_accounts SET endpoints_json='{\"imap\":{}}'")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE connected_accounts SET endpoints_json='not json'")
