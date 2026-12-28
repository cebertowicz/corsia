"""Schema 128 -> 129: connected accounts and legacy Google migration."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest

from connections.connected_accounts import GOOGLE_PROVIDER
from infra.database import initialize_schema
from tests.v041_database import upgraded_v041


ACCOUNT = "person@example.test"
CURSOR = {"account": ACCOUNT, "floor_at": "old-floor", "history_id": "old-history", "last_success_at": "old-success"}


def _fresh() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    initialize_schema(db)
    return db


def test_an_upgraded_database_has_the_complete_connected_accounts_schema() -> None:
    with closing(upgraded_v041()) as db:
        expected_columns = {
            "connected_accounts": {
                "id", "provider", "provider_subject", "address", "capabilities_json", "state",
                "reach_mode", "outside_projects", "credential_key", "cursor_json", "created_by_kind",
                "created_by_id", "signed_in_by_kind", "signed_in_by_id", "created_at", "updated_at",
                "account_kind", "state_cause", "endpoints_json",
            },
            "connected_account_reach": {"account_id", "project_id"},
            "connected_account_audit": {
                "id", "created_at", "account_id", "actor_kind", "actor_id", "action", "revocation_cause",
            },
        }
        for table, columns in expected_columns.items():
            actual = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            assert actual == columns


def test_account_history_survives_remove_with_foreign_keys_enabled() -> None:
    """Remove deletes the account row; its audit record must outlive it."""
    from connections import account_actions

    with closing(upgraded_v041()) as db:
        account_id = "account-google"
        db.execute(
            "INSERT INTO connected_accounts (id,provider,provider_subject,address,capabilities_json,state,reach_mode,"
            "outside_projects,credential_key,cursor_json,created_by_kind,created_by_id,created_at,updated_at) "
            "VALUES (?,?,'sub',?,'[\"mail\"]','connected','all',0,'connected-account--google--account-google',?,'person','p','t','t')",
            (account_id, GOOGLE_PROVIDER, ACCOUNT, json.dumps(CURSOR)),
        )
        db.commit()
        db.execute("PRAGMA foreign_keys=ON")
        account_actions._remove_locally(account_id, ("person", "owner"), db=db)

        assert db.execute("SELECT COUNT(*) FROM connected_accounts WHERE id=?", (account_id,)).fetchone()[0] == 0
        assert db.execute(
            "SELECT action FROM connected_account_audit WHERE account_id=? ORDER BY id", (account_id,),
        ).fetchall()[-1][0] == "remove"
        assert db.execute("PRAGMA foreign_key_list(connected_account_audit)").fetchall() == []


def test_fresh_install_has_final_history_tables_and_audit_causes() -> None:
    with closing(_fresh()) as db:
        assert db.execute("PRAGMA foreign_key_list(connected_account_audit)").fetchall() == []
        row = ("t", "account", "person", "owner", "remove")
        db.execute(
            "INSERT INTO connected_account_audit(created_at, account_id, actor_kind, actor_id, action, revocation_cause) "
            "VALUES (?,?,?,?,?,?)", (*row, "not_signed_in"),
        )
        db.execute(
            "INSERT INTO connected_account_audit(created_at, account_id, actor_kind, actor_id, action, revocation_cause) "
            "VALUES (?,?,?,?,?,?)", (*row, "manual_only"),
        )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO connected_account_audit(created_at, account_id, actor_kind, actor_id, action, revocation_cause) "
                "VALUES (?,?,?,?,?,?)", (*row, "provider_response_text"),
            )


# The transient train-only history schema never reached a development build; migration 128→129 does not repair it.
