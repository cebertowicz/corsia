"""Schema v23 retires rows of pull requests that ended before their end retired them."""

from __future__ import annotations


from infra.schema import SCHEMA_VERSION


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 232
