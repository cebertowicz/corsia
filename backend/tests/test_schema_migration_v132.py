"""Schema 131 -> 132: Microsoft account row metadata and fixed audit causes."""
from __future__ import annotations

import re
from contextlib import closing

from connections.account_state import REGISTRATION_MISCONFIGURED, REVOCATION_CAUSES, STATE_CAUSES
from infra.connected_accounts_schema import AUDIT_TABLE_SQL, CONNECTED_ACCOUNTS_SCHEMA_SQL, _sql_values as schema_sql_values
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.v041_database import upgraded_v041, v041_database


def _literal_check_values(sql: str, column: str) -> frozenset[str]:
    match = re.search(rf"{column} TEXT CHECK\({column} IS NULL OR {column} IN \((.*?)\)\)", sql, re.DOTALL)
    assert match is not None
    return frozenset(re.findall(r"'([^']+)'", match.group(1)))


def test_account_cause_checks_match_the_canonical_cause_sets() -> None:
    assert REGISTRATION_MISCONFIGURED in STATE_CAUSES
    assert schema_sql_values(STATE_CAUSES) in CONNECTED_ACCOUNTS_SCHEMA_SQL
    assert schema_sql_values(REVOCATION_CAUSES) in AUDIT_TABLE_SQL
    assert REVOCATION_CAUSES.isdisjoint(STATE_CAUSES)
    with closing(upgraded_v041()) as db:
        stored = {row["name"]: row["sql"] for row in db.execute(
            "SELECT name,sql FROM sqlite_master WHERE name IN ('connected_accounts','connected_account_audit')")}
    assert _literal_check_values(stored["connected_accounts"], "state_cause") == STATE_CAUSES
    assert _literal_check_values(stored["connected_account_audit"], "revocation_cause") == REVOCATION_CAUSES


def test_an_upgrade_keeps_the_audit_and_accepts_a_manual_only_removal() -> None:
    audit = (
        "INSERT INTO connected_account_audit(created_at,account_id,actor_kind,actor_id,action,revocation_cause) "
        "VALUES (?,'account','person','person',?,?)"
    )
    with closing(v041_database()) as db:
        db.execute(audit, ("before", "sign_out", "not_signed_in"))
        db.commit()
        migrate_to_current(db, SCHEMA_VERSION)
        assert db.execute(
            "SELECT revocation_cause FROM connected_account_audit WHERE created_at='before'"
        ).fetchone()[0] == "not_signed_in"
        db.execute(audit, ("now", "remove", "manual_only"))


