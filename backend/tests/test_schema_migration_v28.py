"""Schema v28 retires any leftover waiting_retry Turn into a dead-boot orphan."""

from __future__ import annotations


from infra.schema import SCHEMA_VERSION


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 231
