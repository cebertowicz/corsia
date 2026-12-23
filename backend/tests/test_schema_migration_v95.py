"""Schema v95 adds empty immutable account billing storage to v94 databases."""
from __future__ import annotations

import sqlite3

from infra.migration_94_to_95_subscription_billing import migrate_94_to_95
from tests.v041_database import assert_upgrade_matches_fresh, upgraded_v041
import pytest


def test_an_upgraded_account_can_record_what_it_costs():
    assert_upgrade_matches_fresh("vendor_account_billing_revisions", "vendor_account_billing_facts")
    db = upgraded_v041()
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("INSERT INTO vendor_account_billing_revisions (account_id,revision) VALUES ('account-codex', 0)")
    fact = ("INSERT INTO vendor_account_billing_facts "
            "(id,account_id,kind,amount_cents,start_date,end_date,charge_day,account_revision,created_at) "
            "VALUES (?,?,'subscription_rate',0,'2026-02-01','2026-03-01',1,0,'now')")
    db.execute(fact, ("fact", "account-codex"))
    assert db.execute("SELECT COUNT(*) FROM vendor_account_billing_facts").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(fact, ("stray", "no-such-account"))
    assert db.execute("PRAGMA index_info(idx_vendor_account_billing_facts_account)").fetchall()
