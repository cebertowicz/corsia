"""Claude's 5-minute / 1-hour prompt-cache writes are recorded, never derived.

The split exists only when the vendor's usage block reports both counts;
``cache_creation_tokens`` and every reader of it stay exactly as they were.
"""

from __future__ import annotations

import sqlite3

import pytest

from infra.cache_write_split import CACHE_WRITE_SPLIT_FIELDS, cache_write_split_from
from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_230_to_231_cache_write_split import migrate_230_to_231
from infra.migration_plan import MigrationError
from infra.provider_usage import TokenUsage, from_anthropic
from infra.schema import SCHEMA_VERSION
from infra.usage_row import PLAN_FIELDS, write_usage_row


class TestCacheWriteSplitFrom:
    def test_both_counts_are_read_from_a_mapping_block(self):
        usage = {
            "cache_creation_input_tokens": 1540,
            "cache_creation": {"ephemeral_5m_input_tokens": 1200, "ephemeral_1h_input_tokens": 340},
        }
        assert cache_write_split_from(usage) == (1200, 340)

    def test_both_counts_are_read_from_an_sdk_object_block(self):
        class Block:
            ephemeral_5m_input_tokens = 1200
            ephemeral_1h_input_tokens = 340

        class Usage:
            cache_creation_input_tokens = 1540
            cache_creation = Block()

        assert cache_write_split_from(Usage()) == (1200, 340)

    def test_absent_block_is_no_split(self):
        assert cache_write_split_from({"input_tokens": 10}) is None

    def test_one_missing_count_is_no_split(self):
        for field in ("ephemeral_1h_input_tokens", "ephemeral_5m_input_tokens"):
            assert cache_write_split_from(
                {"cache_creation_input_tokens": 7, "cache_creation": {field: 7}}
            ) is None

    def test_unusable_counts_are_no_split(self):
        for bad in (-1, "12", True, None, 1.5):
            assert cache_write_split_from({
                "cache_creation_input_tokens": 3,
                "cache_creation": {"ephemeral_5m_input_tokens": bad, "ephemeral_1h_input_tokens": 3},
            }) is None

    def test_reported_zeros_are_a_measured_split(self):
        usage = {
            "cache_creation_input_tokens": 0,
            "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0},
        }
        assert cache_write_split_from(usage) == (0, 0)

    def test_a_split_without_a_usable_total_is_no_split(self):
        block = {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0}
        assert cache_write_split_from({"cache_creation": block}) is None
        assert cache_write_split_from({"cache_creation_input_tokens": "0", "cache_creation": block}) is None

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

    @pytest.mark.parametrize(("five", "one_hour"), [(0, 0), (1200, 340)])
    def test_a_split_that_does_not_add_up_is_unknown_and_the_total_is_kept(self, five, one_hour):
        # Claude Code's result record says 0/0 when no call had a breakdown,
        # and a partial sum when only some calls had one.
        usage = from_anthropic({
            "input_tokens": 4,
            "cache_creation_input_tokens": 1617,
            "cache_creation": {"ephemeral_5m_input_tokens": five, "ephemeral_1h_input_tokens": one_hour},
            "output_tokens": 9,
        })
        assert usage is not None
        assert usage.cache_write_split is None
        assert usage.ledger_row()["cache_creation_tokens"] == 1617
        assert not set(CACHE_WRITE_SPLIT_FIELDS) & set(usage.ledger_row())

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

    def test_a_reported_zero_split_survives_a_sum(self):
        zero = from_anthropic({
            "input_tokens": 1,
            "cache_creation_input_tokens": 0,
            "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0},
        })
        assert (TokenUsage() + zero).cache_write_split == (0, 0)  # type: ignore[operator]
        assert (zero + zero).cache_write_split == (0, 0)  # type: ignore[operator]

    def test_a_difference_carries_no_split(self):
        a = TokenUsage(cache_write=10, cache_write_split=(6, 4))
        b = TokenUsage(cache_write=10, cache_write_split=(8, 1))
        difference = a - b
        assert difference.cache_write_split is None
        assert not set(CACHE_WRITE_SPLIT_FIELDS) & set(difference.ledger_row())


class TestMigration230To231:
    def _version_230(self) -> sqlite3.Connection:
        db = sqlite3.connect(":memory:")
        initialize_schema(db)
        db.execute("DROP INDEX idx_llm_usage_cache_write_split_start")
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
        assert SCHEMA_VERSION == 233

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

    def test_a_failure_inside_the_step_leaves_the_database_as_it_was(self, monkeypatch):
        """Through the real runner: the step must not commit the runner's transaction."""
        db = self._version_230()
        db.execute("PRAGMA user_version=230")
        before = list(db.iterdump())

        def failing(connection):
            migrate_230_to_231(connection)
            raise sqlite3.OperationalError("injected")

        monkeypatch.setitem(MIGRATIONS, 230, failing)
        with pytest.raises(MigrationError, match="database unchanged: injected"):
            migrate_to_current(db, SCHEMA_VERSION)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 230
        assert list(db.iterdump()) == before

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


_SPLIT_BLOCK = {"ephemeral_5m_input_tokens": 1200, "ephemeral_1h_input_tokens": 340}
_RAW_USAGE = {
    "input_tokens": 4,
    "cache_read_input_tokens": 200,
    "cache_creation_input_tokens": 1540,
    "cache_creation": dict(_SPLIT_BLOCK),
}


class TestClaudeCodeSessionRecordsBothNumbers:
    def test_a_call_usage_block_reaches_the_ledger(self, isolated_db, monkeypatch) -> None:
        import subagents.cc_event_usage as cc_event_usage
        from infra.database import get_db
        from subagents.cc_runtime_state import _Live
        from tests.external_harness_usage_helpers import persist_turn

        # The writer stays real; only the pool hand-off runs inline on the
        # test's own connection.
        async def inline(fn, *args, **kwargs):
            return fn(*args, **kwargs)

        monkeypatch.setattr(cc_event_usage, "run_in_db", inline)
        persist_turn("cc-thread", "cc-turn")
        live = _Live(session=None, parent_thread_id=None, name="cc", model="opus")
        live.provider_reported_model = "opus"

        import asyncio

        asyncio.run(cc_event_usage.record_call_llm_usage(
            "cc-thread", live, message_id="msg_01",
            usage=dict(_RAW_USAGE, output_tokens=9), model="claude-opus-4-1",
        ))

        db = get_db()
        try:
            row = db.execute(
                "SELECT cache_creation_tokens, cache_creation_5m_tokens, cache_creation_1h_tokens"
                " FROM llm_usage WHERE turn_id IS NULL"
            ).fetchone()
        finally:
            db.close()
        assert row is not None
        assert tuple(row)[:3] == (1540, 1200, 340)


class TestForkStreamFramesKeepTheNestedBlock:
    async def test_message_start_delta_stop_frames_reach_the_call_receipt(self) -> None:
        from core.fork_cc_context import CCForkContext
        from core.fork_cc_io import _ToolBoundary

        captured = []

        async def on_usage(call_id, model, row):
            captured.append((call_id, model, row))

        context = CCForkContext(target=None, input_tokens=None)
        import asyncio

        boundary = _ToolBoundary(None, context, asyncio.Event(), on_usage=on_usage)
        await boundary.observe({"type": "stream_event", "event": {
            "type": "message_start",
            "message": {"id": "msg_01", "model": "claude-x", "usage": dict(_RAW_USAGE)},
        }})
        await boundary.observe({"type": "stream_event", "event": {
            "type": "message_delta", "usage": {"output_tokens": 9},
        }})
        await boundary.observe({"type": "stream_event", "event": {"type": "message_stop"}})

        assert len(captured) == 1
        call_id, model, row = captured[0]
        assert (call_id, model) == ("msg_01", "claude-x")
        assert row["cache_creation_5m_tokens"] == 1200
        assert row["cache_creation_1h_tokens"] == 340
        assert row["cache_creation_tokens"] == 1540


class TestDetachedCallRecordsBothNumbers:
    def test_the_claude_capture_carries_the_split_into_recorded_usage(self) -> None:
        from types import SimpleNamespace

        from llm.isolated_contract import _TelemetryAccumulator, recorded_usage
        from llm.isolated_contract import _capture_claude_telemetry

        request = SimpleNamespace(_telemetry=_TelemetryAccumulator())
        target = SimpleNamespace(expected_reported_model="claude-x", transport_model="claude-x")
        _capture_claude_telemetry(
            {"usage": dict(_RAW_USAGE, output_tokens=9), "total_cost_usd": 0.01},
            target, request,
        )
        observed = request._telemetry
        assert observed.cache_write_split == (1200, 340)
        assert observed.cache_creation_tokens == 1540

    def test_the_result_records_filled_in_zeros_are_not_recorded(self) -> None:
        from types import SimpleNamespace

        from llm.isolated_contract import _TelemetryAccumulator, _capture_claude_telemetry

        request = SimpleNamespace(_telemetry=_TelemetryAccumulator())
        target = SimpleNamespace(expected_reported_model="claude-x", transport_model="claude-x")
        _capture_claude_telemetry(
            {"usage": dict(_RAW_USAGE, cache_creation=dict.fromkeys(_SPLIT_BLOCK, 0))}, target, request,
        )
        assert request._telemetry.cache_write_split is None
        assert request._telemetry.cache_creation_tokens == 1540

    def test_recorded_usage_adds_the_keys_only_when_both_are_known(self) -> None:
        from llm.isolated_contract import IsolatedStructuredTelemetry, recorded_usage

        def telemetry(split):
            return IsolatedStructuredTelemetry(
                catalog_id="claude-x", harness="claude-code", transport_model="claude-x",
                reported_model="claude-x", prompt_tokens=4, completion_tokens=9,
                cache_creation_tokens=1540, cache_read_tokens=200, total_tokens=1753,
                cost_usd=None, cost_source=None, elapsed_ms=3, usage_available=True,
                cache_write_split=split,
            )

        without = recorded_usage(telemetry(None))
        assert "cache_creation_5m_tokens" not in without
        assert without["cache_creation_tokens"] == 1540
        with_split = recorded_usage(telemetry((1200, 340)))
        assert with_split["cache_creation_5m_tokens"] == 1200
        assert with_split["cache_creation_1h_tokens"] == 340


class TestApiKeyAdaptersRecordBothNumbers:
    def test_the_translation_adapter_reads_the_sdk_usage_object(self) -> None:
        from types import SimpleNamespace

        from llm.providers.anthropic_translation import _parse_usage

        row = _parse_usage(SimpleNamespace(
            input_tokens=4, output_tokens=9,
            cache_creation_input_tokens=1540, cache_read_input_tokens=200,
            cache_creation=SimpleNamespace(
                ephemeral_5m_input_tokens=1200, ephemeral_1h_input_tokens=340),
        ))
        assert row["cache_creation_tokens"] == 1540
        assert row["cache_creation_5m_tokens"] == 1200
        assert row["cache_creation_1h_tokens"] == 340

    def test_the_translation_adapter_without_a_block_adds_no_keys(self) -> None:
        from types import SimpleNamespace

        from llm.providers.anthropic_translation import _parse_usage

        row = _parse_usage(SimpleNamespace(
            input_tokens=4, output_tokens=9,
            cache_creation_input_tokens=0, cache_read_input_tokens=0,
            cache_creation=None,
        ))
        assert "cache_creation_5m_tokens" not in row

    def test_the_stream_merge_keeps_a_split_later_events_omit(self) -> None:
        from types import SimpleNamespace

        from llm.providers.anthropic_streaming import _merge_stream_usage

        start = SimpleNamespace(
            input_tokens=4, cache_read_input_tokens=200,
            cache_creation_input_tokens=1540, cache_creation=SimpleNamespace(
                ephemeral_5m_input_tokens=1200, ephemeral_1h_input_tokens=340),
        )
        running = _merge_stream_usage({}, start)
        assert running["cache_creation_5m_tokens"] == 1200
        # A later event reports only the output count; the split must survive.
        delta = SimpleNamespace(output_tokens=9)
        final = _merge_stream_usage(running, delta)
        assert final["cache_creation_5m_tokens"] == 1200
        assert final["cache_creation_1h_tokens"] == 340
        assert final["completion_tokens"] == 9
        assert final["cache_creation_tokens"] == 1540


    def test_a_chat_call_lands_both_numbers_in_the_ledger(self, isolated_db) -> None:
        """Adapter to ledger: the Turn's logger rebuilds the usage it is given."""
        from types import SimpleNamespace

        from core.turns_util import _log_llm_usage
        from infra.database import get_db
        from llm.providers.anthropic_translation import _parse_usage

        zeros = SimpleNamespace(**dict.fromkeys(_SPLIT_BLOCK, 0))
        for thread_id, written, block in (
            ("with-split", 1540, SimpleNamespace(**_SPLIT_BLOCK)), ("zero", 0, zeros),
            ("filled-in", 1540, zeros), ("without", 1540, None),
        ):
            _log_llm_usage(thread_id, "claude-haiku-4-5", _parse_usage(SimpleNamespace(
                input_tokens=4, output_tokens=9, cache_creation_input_tokens=written,
                cache_read_input_tokens=200, cache_creation=block,
            )))
        db = get_db()
        try:
            rows = {row[0]: tuple(row)[1:] for row in db.execute(
                "SELECT thread_id, cache_creation_tokens, cache_creation_5m_tokens, cache_creation_1h_tokens"
                " FROM llm_usage"
            )}
        finally:
            db.close()
        assert rows == {
            "with-split": (1540, 1200, 340), "zero": (0, 0, 0),
            "filled-in": (1540, None, None), "without": (1540, None, None),
        }

    def test_a_detached_call_on_an_api_key_keeps_both_numbers(self) -> None:
        from types import SimpleNamespace

        from llm.isolated_contract import _TelemetryAccumulator
        from llm.isolated_structured import _capture_native_telemetry

        usage = from_anthropic(dict(_RAW_USAGE, output_tokens=9))
        assert usage is not None
        request = SimpleNamespace(_telemetry=_TelemetryAccumulator())
        _capture_native_telemetry({"receipt": {}, "result": {"usage": usage.ledger_row()}}, request)
        assert request._telemetry.cache_write_split == (1200, 340)


class TestSplitPricedReaders:
    """The recorded 1-hour part prices at its own rate. A row with no 1-hour count
    keeps its old price exactly, and every figure that is not list-price dollars
    stays equal however the split is recorded."""

    # claude-opus-5-6's list rates per million tokens, read 2026-12-23. Literals on
    # purpose: the test must not ask the code under test for its own answer.
    INPUT, OUTPUT, WRITE_5M, WRITE_1H = 4, 20, 5, 8
    # One seeded call: 1000 prompt, 10 completion, 1540 cache write, no cache read.
    # 0.0119 dollars, worked by hand from the rates below.
    CALL = (1000 * INPUT + 10 * OUTPUT + 1540 * WRITE_5M) / 1_000_000
    # The mixed split's 340 one-hour tokens price 3 per million dollars higher:
    # 0.00102, so one mixed call is 0.01292.
    DELTA = 340 * (WRITE_1H - WRITE_5M) / 1_000_000

    @staticmethod
    def _seeded_conn(path, *, split):
        from auth_fixtures import seed_test_accounts
        from core import node_usage_groups as groups
        from model_identity_fixtures import seed_identity_catalog
        from tests.plan_writer_authorizer import raw_plan_seed

        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        initialize_schema(conn)
        seed_test_accounts(conn)
        conn.execute(
            "INSERT OR REPLACE INTO connections "
            "(id,type,provider,status,created_at,updated_at) VALUES ('test-cc','cli','claude-code','available','2026-09-28T00:00:00+00:00','2026-09-30T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO threads (id,user_id,title,agent_enabled,agent_status,created_at,updated_at) "
            "VALUES ('root','test-user','root',1,'active','2026-09-28T00:00:00+00:00','2026-09-30T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO plans (id,owner_kind,owner_id,state,revision,created_at,updated_at) "
            "VALUES ('plan','thread','root','active',1,'2026-09-28T00:00:00+00:00','2026-09-30T00:00:00+00:00')"
        )
        seed_identity_catalog(conn)
        groups.ensure(conn)
        for node in ("a", "b"):
            with raw_plan_seed(conn):
                conn.execute(
                    "INSERT INTO plan_nodes (id,plan_id,parent_id,order_key,kind,title,acceptance_criteria,"
                    "state,commitment_id,requirements_revision,revision,created_at,updated_at) "
                    "VALUES (?, 'plan',NULL,1,'task','task','done','accepted',?,1,1,'2026-09-28T00:00:00+00:00','2026-09-30T00:00:00+00:00')",
                    (node, node),
                )
                conn.execute(
                    "INSERT INTO plan_node_events (id,node_id,provenance,event,prior_state,new_state,created_at) "
                    "VALUES (?,?,'test','accepted','active','accepted','2026-09-30T00:00:00Z')",
                    (f"accept-{node}", node),
                )
        split_cols = ",cache_creation_5m_tokens,cache_creation_1h_tokens" if split is not None else ""
        split_vals = f",{split[0]},{split[1]}" if split is not None else ""
        for node in ("a", "b"):
            conn.execute(
                "INSERT INTO llm_usage (id,thread_id,turn_id,model,prompt_tokens,completion_tokens,"
                "cache_creation_tokens,cache_read_tokens,total_tokens,cost_usd,source,created_at,"
                "plan_id,plan_node_id,plan_attempt_id,plan_commitment_id,plan_usage_role"
                + split_cols +
                ") VALUES (?,?,?, 'claude-code/claude-opus-5-6',1000,10,1540,0,2550,0.05,"
                "'external_harness:claude-code','2026-09-29T12:00:00Z','plan',?,?,?,'execution'"
                + split_vals + ")",
                (f"u-{node}", "root", f"t-{node}", node, node, node),
            )
        conn.commit()
        return conn

    @staticmethod
    def _figures(conn, now):
        from api.measurement_model_cost import query_model_costs
        from api.measurement_scope import resolve_grain
        from api.usage_rollup import refresh_step
        from core.cost_identity import IdentityResolver
        from plans import commitment_cost, usage_cost

        while refresh_step(conn, now):
            pass
        nodes = ["a", "b"]
        dollars = usage_cost.usage_dollars(conn, {"plan_node_id": nodes, "plan_commitment_id": nodes})
        own = usage_cost.own_usage(
            conn, nodes, None,
            lambda c, sql, ids: [dict(r) for r in c.execute(
                sql.format(marks=",".join("?" * len(ids))), ids).fetchall()])
        commitments = commitment_cost.project_many(nodes, db=conn, now=now)
        costs = query_model_costs(
            conn,
            {"scope_project": "all", "scope_agent": None, "user_id": "test-user",
             "grain": resolve_grain("weeks", "UTC", now=now)},
            IdentityResolver(conn),
        )
        hourly = [
            tuple(r) for r in conn.execute(
                "SELECT hour,model,source,records,prompt_tokens,completion_tokens,"
                "cache_creation_tokens,cache_read_tokens,total_tokens,cost_usd,"
                "cache_creation_1h_tokens "
                "FROM llm_usage_hourly ORDER BY hour,model,source"
            )
        ]
        # Both nodes carry the same recorded split, so their figures are identical.
        assert dollars["plan_node_id"]["a"] == dollars["plan_node_id"]["b"]
        assert repr(own["a"]) == repr(own["b"])
        return {"usage_dollars": dollars, "own": own, "commitments": commitments,
                "costs": costs, "hourly": hourly}

    def test_no_split_and_all_five_minute_keep_the_price_exactly(self, tmp_path) -> None:
        from datetime import datetime, timezone

        now = datetime(2026, 10, 5, 12, tzinfo=timezone.utc)
        without = self._seeded_conn(tmp_path / "plain.db", split=None)
        five = self._seeded_conn(tmp_path / "five.db", split=(1540, 0))
        try:
            plain, recorded = self._figures(without, now), self._figures(five, now)
            # Older calls keep their price: a recorded all-5-minute split reads NULL.
            for reader in ("usage_dollars", "own", "commitments", "costs", "hourly"):
                assert plain[reader] == recorded[reader], reader
            # Priced, not unknown, at the hand-worked figure: the fixture catalog has
            # no row for this model, so this also proves the readers resolve the
            # listed price rather than pricing nothing on both sides.
            for column in ("plan_node_id", "plan_commitment_id"):
                for node in ("a", "b"):
                    assert plain["usage_dollars"][column][node] == {
                        "known": pytest.approx(self.CALL), "unknown_rows": 0, "records": 1}, (column, node)
            for node in ("a", "b"):
                assert plain["own"][node]["model_cost_usd"] == {
                    "known": pytest.approx(self.CALL), "unknown_rows": 0}, node
            for commitment, figure in plain["commitments"].items():
                assert figure["model_cost_usd"] == {
                    "known": pytest.approx(self.CALL), "unknown_rows": 0}, commitment
            for row in plain["costs"]:
                assert row["outcome"] == "priced", row["task_id"]
                assert row["dollars"] == pytest.approx(self.CALL), row["task_id"]
        finally:
            without.close()
            five.close()

    def test_the_one_hour_part_prices_at_its_own_rate(self, tmp_path) -> None:
        from datetime import datetime, timezone

        now = datetime(2026, 10, 5, 12, tzinfo=timezone.utc)
        plain = self._seeded_conn(tmp_path / "plain.db", split=None)
        mixed = self._seeded_conn(tmp_path / "mixed.db", split=(1200, 340))
        try:
            f_plain, f_mixed = self._figures(plain, now), self._figures(mixed, now)
            want = self.CALL + self.DELTA
            # Reader by reader, so a reader that missed the 1-hour count is named.
            for column in ("plan_node_id", "plan_commitment_id"):
                for node in ("a", "b"):
                    assert f_mixed["usage_dollars"][column][node]["known"] == pytest.approx(want), (column, node)
            for node in ("a", "b"):
                assert f_mixed["own"][node]["model_cost_usd"]["known"] == pytest.approx(want), node
            for commitment, figure in f_mixed["commitments"].items():
                assert figure["model_cost_usd"]["known"] == pytest.approx(want), commitment
            for row in f_mixed["costs"]:
                # One call per row: its 5-minute part at the 5-minute rate, its 1-hour part at its own.
                assert row["dollars"] == pytest.approx(want), row["task_id"]
            # What is not list-price dollars stays equal: tokens, records, stored charges.
            assert f_mixed["own"]["a"]["tokens"] == f_plain["own"]["a"]["tokens"]
            assert [row["records"] for row in f_mixed["costs"]] == [row["records"] for row in f_plain["costs"]]
            # The hourly rows keep every old column and carry the summed 1-hour count.
            assert [row[:-1] for row in f_mixed["hourly"]] == [row[:-1] for row in f_plain["hourly"]]
            assert [row[-1] for row in f_mixed["hourly"]] == [680]
            assert [row[-1] for row in f_plain["hourly"]] == [0]
        finally:
            plain.close()
            mixed.close()

    def test_calculate_cost_ignores_the_split_keys(self, isolated_db) -> None:
        from infra.database import get_db
        from llm.pricing import calculate_cost

        db = get_db()
        try:
            db.execute(
                "INSERT INTO model_pricing (id,model,effective_date,input_cost_per_token,"
                "output_cost_per_token,cache_creation_cost_per_token,cache_read_cost_per_token,created_at) "
                "VALUES ('p','claude-code/opus','2020-01-01',0.001,0.002,0.003,0.004,'t')"
            )
            db.commit()
            base = {
                "prompt_tokens": 1000, "completion_tokens": 10,
                "cache_creation_tokens": 1540, "cache_read_tokens": 0,
            }
            plain = calculate_cost("claude-code/opus", dict(base), call_time="2026-12-01T00:00:00Z")
            split = calculate_cost(
                "claude-code/opus",
                dict(base, cache_creation_5m_tokens=1200, cache_creation_1h_tokens=340),
                call_time="2026-12-01T00:00:00Z",
            )
            assert plain is not None and plain == split
        finally:
            db.close()
