"""Schema 136 -> 137 creates declared-event intake receipts safely."""
from __future__ import annotations

import sqlite3

from infra.migration_136_to_137_event_intake import migrate_136_to_137
from tests.v041_database import assert_upgrade_matches_fresh, fresh_database, upgraded_v041
import pytest


def _intake_columns() -> set[str]:
    return {
        "id", "event_id", "outcome", "rules_matched", "refusal_code", "producer",
        "origin", "event_type", "at",
    }


def test_an_upgraded_intake_receipt_table_matches_a_fresh_one():
    assert_upgrade_matches_fresh("event_intake_records")
    columns = {row[1] for row in upgraded_v041().execute("PRAGMA table_info(event_intake_records)")}
    assert columns == _intake_columns()


@pytest.mark.parametrize("build", [fresh_database, upgraded_v041])
def test_intake_schema_allows_refusal_then_acceptance_but_only_one_acceptance(build):
    db = build()
    insert = "INSERT INTO event_intake_records (event_id,outcome,rules_matched,at) VALUES (?,?,0,?)"
    db.execute(insert, ("accepted-id", "accepted", "now"))
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        db.execute(insert, ("accepted-id", "accepted", "later"))
    db.execute(insert, ("retry-id", "refused", "now"))
    db.execute(insert, ("retry-id", "accepted", "later"))
    rows = db.execute("SELECT outcome FROM event_intake_records WHERE event_id='retry-id' ORDER BY id").fetchall()
    assert [row[0] for row in rows] == ["refused", "accepted"]
    db.close()
