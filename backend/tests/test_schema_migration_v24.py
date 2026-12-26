"""Schema v24 renames artifact_registrations.node_retired_at to retired_at."""

from __future__ import annotations


from infra.schema import SCHEMA_VERSION


def test_fresh_schema_is_current_version():
    assert SCHEMA_VERSION == 235
