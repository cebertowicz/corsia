"""Calls on a person's own Anthropic or OpenAI key price at published rates.

An own-key call is the one kind of call with a real charge; it used to be
stored with no cost because the ``model_pricing`` table nothing writes to had
no rows. These tests prove the call-time price instead: hand-worked sums
against the maintained list, and rates read from a test-set LiteLLM map.
No test reads the network.
"""

from __future__ import annotations

import pytest


def test_own_key_anthropic_call_gets_a_cost():
    """An own-key Anthropic call with ordinary usage gets its cost.

    This fails on dev: ``calculate_cost`` reads the ``model_pricing`` table,
    nothing writes to it, so the call comes back without a cost.
    """
    from llm.pricing import calculate_cost

    usage = {"prompt_tokens": 1000, "completion_tokens": 500,
             "cache_creation_tokens": 2000, "cache_read_tokens": 3000}
    # claude-sonnet-5-6 on the maintained list: $2 in, $10 out, $2.50 write
    # and $0.10 read per million tokens.
    # 1000 x $2 + 500 x $10 + 2000 x $2.50 + 3000 x $0.10, per million,
    # = $0.0123.
    assert calculate_cost("anthropic/claude-sonnet-5-6", usage) == pytest.approx(0.0123)