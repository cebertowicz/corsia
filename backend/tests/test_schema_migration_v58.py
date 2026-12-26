"""Schema v58 turns blockers placed for anyone but the user into waits."""

from __future__ import annotations


from infra.schema import SCHEMA_VERSION


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 237
