"""Startup migration 7 -> 8 proof against a representative v7 database."""

from __future__ import annotations


from tests.v041_database import assert_upgrade_matches_fresh


def test_upgraded_plan_tables_match_a_fresh_schema() -> None:
    """A later edit to ``infra.plan_schema`` without a new step is caught here, not in production."""
    assert_upgrade_matches_fresh(
        "plan_nodes", "active_turns", "llm_usage", "plan_node_attempts", "plan_tool_dispatches", "plan_node_holds",
    )


