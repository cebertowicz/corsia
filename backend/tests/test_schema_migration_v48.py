"""Schema v48 puts tasks closed before #1887 back onto their plans."""

from __future__ import annotations


from infra.schema import SCHEMA_VERSION


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 233
