"""Schema v22 repairs durable workspace registrations retired by plan settlement."""

from __future__ import annotations


from infra.schema import SCHEMA_VERSION


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 235
