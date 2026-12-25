"""The schema 6 → 7 migration step: idle triggers, search index, ledger drop.

Three changes each needed a stopped instance, so they ride one step. The
runner owns the transaction, the backup, ``user_version`` and both validations
— its own tests cover those. These tests cover what the step itself must get
right, driven through the real runner rather than by calling the step directly.

The legacy DDL below is an explicit snapshot of schema 6 rather than an import
of current source, so these keep describing what we migrate *from* after the
source moves on.
"""

from __future__ import annotations

import sqlite3

import pytest


def _insert_checkpoint(db, cid: str, trigger: str = "pressure"):
    """Insert one checkpoint row in the shape capture and install leave it."""
    db.execute(
        "INSERT INTO checkpoints "
        "(id,thread_id,history_epoch,through_seq,through_message_id,trigger,mode,"
        " status,source_harness,source_model,writer_harness,writer_model,"
        " continuity_base_revision,continuity_base_snapshot_json,raw_result,"
        " continuity_snapshot_json,started_at) "
        "VALUES (?,?,0,1,'m-1',?,'cold','installed','native','m','native','m',"
        " 0,'[]',?,?,'t0')",
        (cid, "t1", trigger, f"narrative for {cid}", '[{"statement":"kept"}]'),
    )


def test_fresh_schema_accepts_an_idle_checkpoint():
    """The vocabulary widens at the source of truth, not only in the step."""
    from infra.checkpoint_schema import CHECKPOINT_SCHEMA_SQL

    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE threads (id TEXT PRIMARY KEY)")
        db.executescript(CHECKPOINT_SCHEMA_SQL)
        db.execute("INSERT INTO threads (id) VALUES ('t1')")
        _insert_checkpoint(db, "cp-idle", trigger="idle")
        assert db.execute(
            "SELECT trigger FROM checkpoints WHERE id='cp-idle'"
        ).fetchone()[0] == "idle"
    finally:
        db.close()


def test_fresh_schema_still_refuses_an_unknown_trigger():
    """Widening is exact: 'idle' joins the vocabulary, nothing else does."""
    from infra.checkpoint_schema import CHECKPOINT_SCHEMA_SQL

    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE threads (id TEXT PRIMARY KEY)")
        db.executescript(CHECKPOINT_SCHEMA_SQL)
        db.execute("INSERT INTO threads (id) VALUES ('t1')")
        with pytest.raises(sqlite3.IntegrityError):
            _insert_checkpoint(db, "cp-bogus", trigger="whenever")
    finally:
        db.close()
