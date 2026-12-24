"""Schema v38 widens checkpoint triggers without losing retained rows."""

from __future__ import annotations

import sqlite3
import pytest
from tests.v041_database import upgraded_v041


def test_an_upgrade_keeps_checkpoints_and_admits_an_agent_trigger():
    db = upgraded_v041()
    insert = (
        "INSERT INTO checkpoints "
        "(id,thread_id,history_epoch,through_seq,through_message_id,trigger,mode,status,"
        "source_harness,source_model,writer_harness,writer_model,continuity_base_revision,"
        "continuity_base_snapshot_json,started_at) "
        "VALUES (?,'thread-1',0,4,'message-4',?,'cold','installed',"
        "'native','test','native','test',0,'[]','t1')"
    )
    try:
        assert [tuple(row) for row in db.execute("SELECT id, trigger FROM checkpoints")] == [("checkpoint-1", "idle")]
        db.execute(insert, ("agent-row", "agent"))
        assert db.execute("SELECT trigger FROM checkpoints WHERE id='agent-row'").fetchone()[0] == "agent"
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(insert, ("other-row", "unknown"))
        triggers = {
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )
        }
        assert {
            "checkpoints_fts_insert",
            "checkpoints_fts_delete",
            "checkpoints_fts_update",
        } <= triggers
    finally:
        db.close()
