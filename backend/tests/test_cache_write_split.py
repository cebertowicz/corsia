"""Claude's 5-minute / 1-hour prompt-cache writes are recorded, never derived.

The split exists only when the vendor's usage block reports both counts;
``cache_creation_tokens`` and every reader of it stay exactly as they were.
"""

from __future__ import annotations

import sqlite3

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS
from infra.migration_230_to_231_cache_write_split import migrate_230_to_231
from infra.provider_usage import TokenUsage, cache_write_split_from, from_anthropic
from infra.schema import SCHEMA_VERSION
from infra.usage_row import CACHE_WRITE_SPLIT_FIELDS, PLAN_FIELDS, write_usage_row


class TestCacheWriteSplitFrom:
    def test_both_counts_are_read_from_a_mapping_block(self):
        usage = {"cache_creation": {"ephemeral_5m_input_tokens": 1200, "ephemeral_1h_input_tokens": 340}}
        assert cache_write_split_from(usage) == (1200, 340)

    def test_both_counts_are_read_from_an_sdk_object_block(self):
        class Block:
            ephemeral_5m_input_tokens = 1200
            ephemeral_1h_input_tokens = 340

        class Usage:
            cache_creation = Block()

        assert cache_write_split_from(Usage()) == (1200, 340)

    def test_absent_block_is_no_split(self):
        assert cache_write_split_from({"input_tokens": 10}) is None

    def test_one_missing_count_is_no_split(self):
        assert cache_write_split_from({"cache_creation": {"ephemeral_1h_input_tokens": 7}}) is None
        assert cache_write_split_from({"cache_creation": {"ephemeral_5m_input_tokens": 7}}) is None

    def test_unusable_counts_are_no_split(self):
        for bad in (-1, "12", True, None, 1.5):
            assert cache_write_split_from(
                {"cache_creation": {"ephemeral_5m_input_tokens": bad, "ephemeral_1h_input_tokens": 3}}
            ) is None

    def test_reported_zeros_are_a_measured_split(self):
        usage = {"cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0}}
        assert cache_write_split_from(usage) == (0, 0)

    def test_non_mapping_block_is_no_split(self):
        assert cache_write_split_from({"cache_creation": "1200"}) is None


class TestFromAnthropicCarriesTheSplit:
    def test_nested_block_lands_on_the_usage(self):
        usage = from_anthropic({
            "input_tokens": 4,
            "cache_read_input_tokens": 200,
            "cache_creation_input_tokens": 1540,
            "cache_creation": {"ephemeral_5m_input_tokens": 1200, "ephemeral_1h_input_tokens": 340},
            "output_tokens": 9,
        })
        assert usage is not None
        assert usage.cache_write_split == (1200, 340)
        assert usage.cache_write == 1540
        assert usage.total == 1753

    def test_split_may_disagree_with_the_total_and_is_still_stored(self):
        # The rule is "store what the vendor reports": a split that does not
        # add up to cache_creation_input_tokens is stored as reported.
        usage = from_anthropic({
            "input_tokens": 4,
            "cache_creation_input_tokens": 9999,
            "cache_creation": {"ephemeral_5m_input_tokens": 1200, "ephemeral_1h_input_tokens": 340},
            "output_tokens": 9,
        })
        assert usage is not None
        assert usage.cache_write_split == (1200, 340)
        assert usage.cache_write == 9999

    def test_no_block_leaves_no_split(self):
        usage = from_anthropic({"input_tokens": 4, "output_tokens": 9})
        assert usage is not None
        assert usage.cache_write_split is None

    def test_ledger_row_omits_the_keys_when_no_split_is_reported(self):
        usage = from_anthropic({"input_tokens": 4, "cache_creation_input_tokens": 500, "output_tokens": 9})
        row = usage.ledger_row()  # type: ignore[union-attr]
        assert "cache_creation_5m_tokens" not in row
        assert "cache_creation_1h_tokens" not in row
        assert row["cache_creation_tokens"] == 500

    def test_ledger_row_adds_both_keys_only_when_the_split_is_known(self):
        usage = from_anthropic({
            "input_tokens": 4,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 1540,
            "cache_creation": {"ephemeral_5m_input_tokens": 1200, "ephemeral_1h_input_tokens": 340},
            "output_tokens": 9,
        })
        row = usage.ledger_row()  # type: ignore[union-attr]
        assert row["cache_creation_5m_tokens"] == 1200
        assert row["cache_creation_1h_tokens"] == 340
        assert row["cache_creation_tokens"] == 1540
        assert row["total_tokens"] == 1553


class TestSplitArithmetic:
    def test_a_zeroed_starting_value_does_not_erase_a_split(self):
        start = TokenUsage()
        call = from_anthropic({
            "input_tokens": 2,
            "cache_creation_input_tokens": 10,
            "cache_creation": {"ephemeral_5m_input_tokens": 6, "ephemeral_1h_input_tokens": 4},
        })
        assert (start + call).cache_write_split == (6, 4)  # type: ignore[operator]

    def test_a_writing_part_without_a_split_makes_the_sum_unknown(self):
        with_split = from_anthropic({
            "input_tokens": 2,
            "cache_creation_input_tokens": 10,
            "cache_creation": {"ephemeral_5m_input_tokens": 6, "ephemeral_1h_input_tokens": 4},
        })
        without = from_anthropic({"input_tokens": 1, "cache_creation_input_tokens": 3})
        assert (with_split + without).cache_write_split is None  # type: ignore[operator]
        assert (without + with_split).cache_write_split is None  # type: ignore[operator]

    def test_an_unreported_write_count_makes_the_sum_unknown(self):
        with_split = from_anthropic({
            "input_tokens": 2,
            "cache_creation_input_tokens": 10,
            "cache_creation": {"ephemeral_5m_input_tokens": 6, "ephemeral_1h_input_tokens": 4},
        })
        # A measured-zero write contributes nothing; an unknown one poisons it.
        unknown_write = TokenUsage(unreported=frozenset({"cache_write"}))
        assert (with_split + unknown_write).cache_write_split is None  # type: ignore[operator]
        assert (unknown_write + with_split).cache_write_split is None  # type: ignore[operator]

    def test_known_splits_add_per_number(self):
        one = from_anthropic({
            "input_tokens": 1,
            "cache_creation_input_tokens": 10,
            "cache_creation": {"ephemeral_5m_input_tokens": 6, "ephemeral_1h_input_tokens": 4},
        })
        two = from_anthropic({
            "input_tokens": 1,
            "cache_creation_input_tokens": 11,
            "cache_creation": {"ephemeral_5m_input_tokens": 2, "ephemeral_1h_input_tokens": 9},
        })
        assert (one + two).cache_write_split == (8, 13)  # type: ignore[operator]

    def test_no_part_with_a_split_yields_none(self):
        zeroed_writes = from_anthropic({"input_tokens": 1, "cache_creation_input_tokens": 0})
        assert (zeroed_writes + zeroed_writes).cache_write_split is None  # type: ignore[operator]

    def test_subtraction_needs_both_splits(self):
        with_split = TokenUsage(cache_write=10, cache_write_split=(6, 4))
        without = TokenUsage(cache_write=3)
        assert (with_split - without).cache_write_split is None
        assert (without - with_split).cache_write_split is None

    def test_subtraction_of_known_splits_is_clamped_per_number(self):
        a = TokenUsage(cache_write=10, cache_write_split=(6, 4))
        b = TokenUsage(cache_write=10, cache_write_split=(8, 1))
        assert (a - b).cache_write_split == (0, 3)

class TestMigration230To231:
    def _version_230(self) -> sqlite3.Connection:
        db = sqlite3.connect(":memory:")
        initialize_schema(db)
        db.execute("ALTER TABLE llm_usage DROP COLUMN cache_creation_5m_tokens")
        db.execute("ALTER TABLE llm_usage DROP COLUMN cache_creation_1h_tokens")
        db.execute(
            "INSERT INTO llm_usage (id, thread_id, model, created_at, prompt_tokens,"
            " cache_creation_tokens) VALUES ('old', 't', 'claude-x', '2026-12-23T00:00:00Z', 5, 500)"
        )
        db.commit()
        return db

    def test_the_step_is_registered_and_the_version_is_current(self):
        assert MIGRATIONS[230] is migrate_230_to_231
        assert SCHEMA_VERSION == 231

    def test_upgrade_keeps_old_rows_null_and_new_writes_land(self):
        db = self._version_230()
        migrate_230_to_231(db)
        db.commit()
        old = db.execute(
            "SELECT cache_creation_tokens, cache_creation_5m_tokens, cache_creation_1h_tokens"
            " FROM llm_usage WHERE id='old'"
        ).fetchone()
        assert old == (500, None, None)
        write_usage_row(
            db, usage_id="new", thread_id="t", turn_id=None, model="claude-x",
            measured={
                "prompt_tokens": 4, "completion_tokens": 9,
                "cache_creation_tokens": 1540, "cache_read_tokens": 0, "total_tokens": 1553,
                "cost_usd": None,
                "cache_creation_5m_tokens": 1200, "cache_creation_1h_tokens": 340,
            },
            ttft_ms=None, binding={field: None for field in PLAN_FIELDS},
            source="test", now_iso="2026-12-23T00:00:01Z",
        )
        new = db.execute(
            "SELECT cache_creation_tokens, cache_creation_5m_tokens, cache_creation_1h_tokens"
            " FROM llm_usage WHERE id='new'"
        ).fetchone()
        assert new == (1540, 1200, 340)

    def test_a_row_written_without_a_split_stays_null(self):
        db = self._version_230()
        migrate_230_to_231(db)
        write_usage_row(
            db, usage_id="plain", thread_id="t", turn_id=None, model="claude-x",
            measured={
                "prompt_tokens": 4, "completion_tokens": 9,
                "cache_creation_tokens": 0, "cache_read_tokens": 0, "total_tokens": 13,
                "cost_usd": None,
            },
            ttft_ms=None, binding={field: None for field in PLAN_FIELDS},
            source="test", now_iso="2026-12-23T00:00:01Z",
        )
        row = db.execute(
            "SELECT cache_creation_5m_tokens, cache_creation_1h_tokens FROM llm_usage WHERE id='plain'"
        ).fetchone()
        assert row == (None, None)

    def test_rerunning_the_step_changes_nothing(self):
        db = self._version_230()
        migrate_230_to_231(db)
        db.execute("UPDATE llm_usage SET cache_creation_5m_tokens=7 WHERE id='old'")
        migrate_230_to_231(db)
        assert db.execute("SELECT cache_creation_5m_tokens FROM llm_usage WHERE id='old'").fetchone()[0] == 7

    def test_a_database_with_no_usage_table_is_left_alone(self):
        db = sqlite3.connect(":memory:")
        migrate_230_to_231(db)
        assert db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0

    def test_the_fresh_schema_has_the_same_columns(self):
        db = sqlite3.connect(":memory:")
        initialize_schema(db)
        columns = {row[1] for row in db.execute("PRAGMA table_info(llm_usage)")}
        assert set(CACHE_WRITE_SPLIT_FIELDS) <= columns


class TestReplayDoesNotConflictWithTheSplit:
    """A receipt stored without the split must match the same call's replay."""

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        initialize_schema(db)
        db.execute(
            "INSERT INTO threads (id,user_id,model,created_at,updated_at) VALUES ('t','user','claude-x','t','t')"
        )
        db.execute(
            "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch) "
            "VALUES ('turn-1','t',0,'claude-x','running','t','boot')"
        )
        db.execute(
            "INSERT INTO checkpoints (id,thread_id,history_epoch,through_seq,"
            "through_message_id,trigger,mode,status,source_harness,source_model,"
            "writer_harness,writer_model,continuity_base_revision,"
            "continuity_base_snapshot_json,started_at) "
            "VALUES ('cp-1','t',0,0,'origin','idle','cold','installed','x','x','x','x',0,'[]','t')"
        )
        db.commit()
        return db

    @staticmethod
    def _measured(*, with_split: bool) -> dict:
        usage = from_anthropic({
            "input_tokens": 4,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 1540,
            "output_tokens": 9,
            **({"cache_creation": {"ephemeral_5m_input_tokens": 1200, "ephemeral_1h_input_tokens": 340}}
               if with_split else {}),
        })
        return usage.ledger_row()  # type: ignore[union-attr]

    def test_a_pending_old_receipt_survives_a_replayed_call_with_the_split(self):
        from infra.turn_usage_receipts import project_turn_usage_receipt, store_turn_usage_receipt

        db = self._db()
        stored = store_turn_usage_receipt(
            db, thread_id="t", turn_id="turn-1", usage_key="message:1", model="claude-x",
            measured=self._measured(with_split=False), ttft_ms=None,
            source="conversation", now_iso="2026-12-23T00:00:00Z",
        )
        assert stored is not None
        identity, inserted, _ = stored
        replay = store_turn_usage_receipt(
            db, thread_id="t", turn_id="turn-1", usage_key="message:1", model="claude-x",
            measured=self._measured(with_split=True), ttft_ms=None,
            source="conversation", now_iso="2026-12-23T00:00:01Z",
        )
        assert replay == (identity, False, replay[2])
        projection = project_turn_usage_receipt(db, "turn-1", identity)
        assert projection is not None and projection.inserted is True
        rows = db.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0]
        assert rows == 1
        # The stored receipt predates the split, so the row records no split.
        assert db.execute(
            "SELECT cache_creation_5m_tokens, cache_creation_1h_tokens FROM llm_usage"
        ).fetchone()[:2] == (None, None)

    def test_a_projected_old_row_survives_a_replayed_call_with_the_split(self):
        from infra.turn_usage_receipts import project_turn_usage_receipt, store_turn_usage_receipt

        db = self._db()
        stored = store_turn_usage_receipt(
            db, thread_id="t", turn_id="turn-1", usage_key="message:1", model="claude-x",
            measured=self._measured(with_split=False), ttft_ms=None,
            source="conversation", now_iso="2026-12-23T00:00:00Z",
        )
        assert stored is not None
        identity, _, _ = stored
        project_turn_usage_receipt(db, "turn-1", identity)
        replay = store_turn_usage_receipt(
            db, thread_id="t", turn_id="turn-1", usage_key="message:1", model="claude-x",
            measured=self._measured(with_split=True), ttft_ms=None,
            source="conversation", now_iso="2026-12-23T00:00:01Z",
        )
        assert replay is not None and replay[0] == identity and replay[1] is True
        assert db.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0] == 1

    def test_a_checkpoint_receipt_survives_a_replayed_call_with_the_split(self):
        from infra.checkpoint_usage import freeze_binding, record_call

        db = self._db()
        unbound = dict.fromkeys(PLAN_FIELDS)
        freeze_binding("cp-1", unbound, db=db)
        assert record_call(
            "cp-1", "call:1", "claude-x", self._measured(with_split=False),
            now_iso="2026-12-23T00:00:00Z", db=db,
        ) is True
        assert record_call(
            "cp-1", "call:1", "claude-x", self._measured(with_split=True),
            now_iso="2026-12-23T00:00:01Z", db=db,
        ) is False
        assert db.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0] == 1

    def test_a_genuinely_different_measurement_still_conflicts(self):
        from infra.checkpoint_usage import freeze_binding, record_call

        db = self._db()
        freeze_binding("cp-1", dict.fromkeys(PLAN_FIELDS), db=db)
        record_call(
            "cp-1", "call:1", "claude-x", self._measured(with_split=False),
            now_iso="2026-12-23T00:00:00Z", db=db,
        )
        different = {**self._measured(with_split=True), "completion_tokens": 99}
        from infra.turn_usage_receipts import UsageReceiptConflictError
        try:
            record_call(
                "cp-1", "call:1", "claude-x", different,
                now_iso="2026-12-23T00:00:01Z", db=db,
            )
        except UsageReceiptConflictError:
            return
        raise AssertionError("a different measurement must still conflict")

