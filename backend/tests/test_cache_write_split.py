"""Claude's 5-minute / 1-hour prompt-cache writes are recorded, never derived.

The split exists only when the vendor's usage block reports both counts;
``cache_creation_tokens`` and every reader of it stay exactly as they were.
"""

from __future__ import annotations

from infra.provider_usage import TokenUsage, cache_write_split_from, from_anthropic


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