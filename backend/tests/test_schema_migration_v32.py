"""Schema v32 re-derives every stored plan parent from owner identity (#2077)."""

from __future__ import annotations


from infra.schema import SCHEMA_VERSION


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 235


